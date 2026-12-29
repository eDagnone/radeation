"""Verify independent IR-summary predictions against three command executors.

python -m tools.gcn_oracle.verify_ir_summaries ROM --oracle ORIGINAL \
    --compiled COMPILED --report summary.json

Only entry facts and raw fresh-read evidence bind expressions. No observed
return value, context output or write value contributes to any prediction.
"""
from __future__ import annotations

import argparse
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path

from radeation_cli.atombios.decompile import decompile_rom
from radeation_cli.atombios.ir import intrinsic, constant, variable
from radeation_cli.atombios.routine_summary import expression_value, summarize_routine
from tools.gcn_oracle.verify_atom_decompile import difference, execute, run_binary


def entry_bindings(inputs, seed=0):
    parameters = inputs.get('parameters', {})
    result = {f'entry.PS[{i}]': parameters.get(str(i), (seed + i) & 0xffffffff) for i in range(256)}
    result.update(('entry.ctx.' + name, 0) for name in
                  ('equal', 'above', 'quotient', 'remainder', 'data_block', 'shift', 'fb_base', 'io_attr', 'reg_block', 'io_mode'))
    result.update((f'entry.scratch[{i}]', 0) for i in range(4096))
    return result


def observation_paths(result):
    """Recover invocation ancestry from visits, available in every oracle."""
    paths, occurrences = {}, {}
    previous = None
    for visit in result.visits:
        call = visit['call']
        if call not in paths:
            if previous is None:
                paths[call] = ()
            else:
                parent = previous['call']
                key = parent, previous['table'], previous['offset']
                occurrence = occurrences.get(key, 0)
                occurrences[key] = occurrence + 1
                paths[call] = paths[parent] + ((previous['table'], previous['offset'], occurrence),)
        previous = visit
    return paths


def raw_observations(result) -> list[dict]:
    if 'raw-hardware-events-v1' not in getattr(result, 'capabilities', ()):
        raise ValueError('independent oracle lacks raw-hardware-events-v1 capability')
    paths = observation_paths(result)
    return [dict(read, hardware_sequence=read['sequence'], sequence=index, call_path=paths[read['call']])
            for index, read in enumerate(result.physical_reads)]


def predict(summary, reads, bindings):
    """Select exactly one guarded return and predict outputs plus every write.

    Read identity includes call ancestry, site and sequence. This refuses extra,
    missing and reordered raw observations, rather than aliasing by address.
    """
    for index, expression in summary.entry_parameters:
        if expression_value(expression, bindings) != bindings[f'entry.PS[{index}]']:
            raise ValueError('entry parameter assumption is not satisfied')
    for name, expression in summary.entry_context:
        if expression_value(expression, bindings) != bindings['entry.ctx.' + name]:
            raise ValueError('entry context assumption is not satisfied')
    for index, expression in summary.entry_scratch:
        if expression_value(expression, bindings) != bindings[f'entry.scratch[{index}]']:
            raise ValueError('entry scratch assumption is not satisfied')
    matches = []
    for path in summary.returning_paths:
        bound = dict(bindings)
        cursor, writes, calls, hardware = 0, [], [], []
        seen_names, seen_identities = set(), set()
        def consume(effects, repeated: bool = False) -> None:
            nonlocal cursor
            for effect in effects:
                if effect.guard is not None and not expression_value(effect.guard, bound):
                    continue
                if effect.kind == 'loop':
                    loop = effect.loop
                    if loop is None or not loop.iterations:
                        raise ValueError('invalid polling loop contract')
                    names = {str(e.value.value) for v in loop.iterations for e in v.effects if e.kind == 'read'}
                    for variant in loop.iterations:
                        body_reads = [e for e in variant.effects if e.kind == 'read']
                        if len({e.identity for e in body_reads}) != len(body_reads) or len({e.value for e in body_reads}) != len(body_reads):
                            raise ValueError('duplicate or invalid raw-read identity in loop')
                    for _ in range(len(reads) + 1):
                        for name in names:
                            bound.pop(name, None)
                        baseline = cursor, dict(bound), len(writes), len(calls), len(hardware)
                        selected = []
                        for variant in loop.iterations:
                            cursor = baseline[0]
                            bound.clear()
                            bound.update(baseline[1])
                            del writes[baseline[2]:]
                            del calls[baseline[3]:]
                            del hardware[baseline[4]:]
                            try:
                                consume(variant.effects, repeated=True)
                                if expression_value(variant.condition, bound):
                                    selected.append((variant.repeat, cursor, dict(bound), writes[baseline[2]:], calls[baseline[3]:], hardware[baseline[4]:]))
                            except KeyError:
                                pass
                        if len(selected) != 1:
                            raise KeyError('polling trace has no unique guarded iteration')
                        repeat, cursor, chosen, emitted_writes, emitted_calls, emitted_hardware = selected[0]
                        bound.clear()
                        bound.update(chosen)
                        del writes[baseline[2]:]
                        writes.extend(emitted_writes)
                        del calls[baseline[3]:]
                        calls.extend(emitted_calls)
                        del hardware[baseline[4]:]
                        hardware.extend(emitted_hardware)
                        if not repeat:
                            bound[str(loop.terminated.value)] = 1
                            break
                    else:
                        raise KeyError('polling trace has no exit')
                elif effect.kind == 'read':
                    if effect.value is None or effect.value.kind != 'variable' or not str(effect.value.value).startswith('read.'):
                        raise ValueError('invalid raw-read identity')
                    name = str(effect.value.value)
                    if not repeated:
                        if name in seen_names or effect.identity in seen_identities:
                            raise ValueError('duplicate or invalid raw-read identity')
                        seen_names.add(name)
                        seen_identities.add(effect.identity)
                    if cursor >= len(reads):
                        raise KeyError('missing raw read')
                    read = reads[cursor]
                    identity = effect.call_path, effect.source.table_index, effect.source.table_offset, effect.domain, expression_value(effect.address, bound)
                    observed = read['call_path'], read['table'], read['offset'], read['domain'], read['address']
                    if (identity != observed or read.get('sequence') != cursor or
                            not isinstance(read['value'], int) or not 0 <= read['value'] <= 0xffffffff):
                        raise KeyError('raw-read identity/order mismatch')
                    hardware.append((effect.source.table_index, effect.source.table_offset, effect.domain, read['address'], read['value'], 'read', effect.call_path))
                    for domain, address, mask, value in summary.read_constraints:
                        if domain == read['domain'] and address == read['address'] and read['value'] & mask != value:
                            raise KeyError('declared read precondition is not satisfied')
                    bound[name] = read['value']
                    cursor += 1
                elif effect.kind == 'write':
                    writes.append((effect.source.table_index, effect.source.table_offset, effect.domain,
                        expression_value(effect.address, bound), expression_value(effect.value, bound)))
                    hardware.append((*writes[-1], 'write', effect.call_path))
                elif effect.kind == 'call':
                    calls.append((effect.callee, effect.parameter_base))
        try:
            consume(path.effects)
            if cursor != len(reads) or not expression_value(path.condition, bound):
                continue
            selectors = [0] * 8
            for _, _, domain, address, value in writes:
                if domain == 'MMIO' and 0x80 <= address <= 0x8e and address % 2 == 0:
                    selectors[(address - 0x80) // 2] = value
            matches.append(dict(
                parameter_state=[expression_value(dict(path.parameters).get(i, variable(f'entry.PS[{i}]')), bound) for i in range(summary.limits.parameter_dwords)],
                scratch_state=[expression_value(dict(path.scratch).get(i, variable(f'entry.scratch[{i}]')), bound) for i in range(summary.limits.scratch_dwords)],
                selectors=selectors,
                parameters={i: expression_value(value, bound) for i, value in path.parameters},
                context={name: expression_value(value, bound) for name, value in path.context},
                workspace=[expression_value(value, bound) for value in path.workspace],
                scratch={i: expression_value(value, bound) for i, value in path.scratch},
                writes=writes, calls=calls, hardware_events=hardware))
        except KeyError:
            continue
    if len(matches) != 1:
        raise ValueError(f'expected exactly one returning path with complete raw reads; found {len(matches)}')
    return matches[0]


def compare_prediction(predicted, result):
    if result.error or result.final is None:
        return dict(path='execution', diagnostic=result.error or 'no final snapshot')
    paths = observation_paths(result)
    actual_hardware = [(e['table'], e['offset'], e['domain'], e['address'], e['value'], e['event'], paths[e['call']]) for e in getattr(result, 'hardware_events', ())]
    found = difference(predicted.get('hardware_events', []), actual_hardware, 'hardware_events')
    for field, actual in (('parameter_state', 'parameters'), ('scratch_state', 'scratch'), ('selectors', 'selectors')):
        if field in predicted:
            found = found or difference(predicted[field], result.final[actual], field)
    found = found or difference(predicted['writes'], [tuple(w) for w in result.writes], 'physical_writes')
    for index, value in predicted['parameters'].items():
        found = found or difference(value, result.final['parameters'][index], f'PS[{index}]')
    for name, value in predicted['context'].items():
        found = found or difference(value, result.final['shared'][name], 'context.' + name)
    for index, value in predicted.get('scratch', {}).items():
        found = found or difference(value, result.final['scratch'][index], f'scratch[{index}]')
    root = next((call for call in result.calls if call['table'] == result.visits[0]['table'] and call['parameter_base'] == 0), None)
    found = found or difference(predicted['workspace'], root['workspace'] if root else None, 'workspace')
    descendant_invocations = sorted((call for call in result.calls if root and call['call'] != root['call']), key=lambda c: c['call'])
    return found or difference(predicted['calls'], [(c['table'], c['parameter_base']) for c in descendant_invocations], 'calls')


def validate_summary(summary, program, data) -> None:
    canonical = summarize_routine(program, data, summary.table_index,
                                 entry_parameters=dict(summary.entry_parameters),
                                 entry_context=dict(summary.entry_context), entry_scratch=dict(summary.entry_scratch), read_constraints={(d, a): (m, v) for d, a, m, v in summary.read_constraints}, limits=summary.limits)
    if summary != canonical:
        raise ValueError('summary differs from source-verified semantic IR derivation')


def cases(data):
    for table in (59, 63):
        for branch in (0, 0x2000):
            yield dict(name=f'table{table}-branch-{branch}', table=table, seed=0,
                inputs=dict(parameters={'0': 0x03012345}, reads=[
                    dict(domain='MMIO', address=0xaec, values=[branch]),
                    dict(domain='MMIO', address=0xa92, values=[0, 0xffffffff, 0x12345678, 0x87654321, 0xabcdef12, 0x10203040]),
                    dict(domain='MMIO', address=0xa57, values=[0, 0xffffffff, 0x12345678, 0x87654321])]))
    for selector in range(128):
        for first in (0, 16, 0x3ffffff):
            yield dict(name=f'table48-selector-{selector}-first-{first}', table=48, seed=0,
                inputs=dict(reads=[dict(domain='MMIO', address=0x83, values=[first, selector << 8]),
                    dict(domain='MMIO', address=0x182, values=[first]),
                    dict(domain='MMIO', address=0x180, values=[0x100000, 0x200000])]))
    for test, divisor in ((0, 0x200000), (0x100000, 0), (0x100000, 0x200000)):
        yield dict(name=f'table48-tahiti-test-{test}-divisor-{divisor}', table=48, seed=0,
            inputs=dict(reads=[dict(domain='MMIO', address=0x83, values=[16, 0]),
                dict(domain='MMIO', address=0x182, values=[0x3ffffff]),
                dict(domain='MMIO', address=0x180, values=[test, divisor])]))


def verify(rom, oracle=None, compiled=None, *, selected_cases=None) -> dict:
    data = rom.read_bytes()
    program = decompile_rom(data)
    executable_ir = program.to_dict()
    selected_cases = list(selected_cases if selected_cases is not None else cases(data))
    summaries = {table: summarize_routine(program, data, table,
        entry_parameters={0: intrinsic('insert', variable('entry.PS[0]'), constant(3), constant(24), constant(8))} if table == 63 else None,
        entry_context=dict(reg_block=0, io_mode=0)) for table in sorted({c['table'] for c in selected_cases})}
    checks, controls = [], set()
    for summary in summaries.values():
        validate_summary(summary, program, data)
    for case in selected_cases:
        inputs, seed = case.get('inputs', {}), case.get('seed', 0)
        summary = summaries[case['table']]
        ir = execute(data, executable_ir, case['table'], seed, inputs)
        reads = raw_observations(ir)
        predicted = predict(summary, reads, entry_bindings(inputs, seed))
        checks.append(dict(name=case['name'], executor='IR', difference=compare_prediction(predicted, ir)))
        for name, binary_path in (('Linux', oracle), ('compiled', compiled)):
            if binary_path:
                result, metadata = run_binary(binary_path, rom, case['table'], seed, inputs)
                independent = predict(summary, raw_observations(result), entry_bindings(inputs, seed))
                checks.append(dict(name=case['name'], executor=name,
                    difference=difference(predicted, independent, 'independent_prediction') or compare_prediction(independent, result), execution=metadata, read_verification='independently-observed'))
        if reads:
            for name, changed in (('missing-read', reads[:-1]), ('extra-read', [*reads, reads[-1]]),
                                  ('read-alias', [dict(read, offset=read['offset'] + 1) if i == 0 else read for i, read in enumerate(reads)])):
                try:
                    predict(summary, changed, entry_bindings(inputs, seed))
                except ValueError:
                    controls.add(name)
                else:
                    raise AssertionError('control accepted ' + name)
        if len(reads) > 1:
            changed = reads[:]
            changed[0], changed[1] = changed[1], changed[0]
            try:
                predict(summary, changed, entry_bindings(inputs, seed))
            except ValueError:
                controls.add('reordered-read')
            else:
                raise AssertionError('control accepted reordered-read')
        if predicted['writes']:
            for name, changed in (('missing-write', predicted['writes'][:-1]),
                                  ('extra-write', [*predicted['writes'], predicted['writes'][-1]]),
                                  ('reordered-write', list(reversed(predicted['writes'])))):
                if compare_prediction(dict(predicted, writes=changed), ir) is None:
                    raise AssertionError('control accepted ' + name)
                controls.add(name)
    damaged = replace(next(iter(summaries.values())), source_sha256='0' * 64)
    try:
        validate_summary(damaged, program, data)
    except ValueError:
        controls.add('summary-source-corruption')
    else:
        raise AssertionError('control accepted summary-source-corruption')
    return dict(schema='atombios-ir-summary-verification-v1', source_sha256=sha256(data).hexdigest(),
                cases=selected_cases, checks=checks, controls=sorted(controls),
                summaries={str(k): v.to_dict() for k, v in summaries.items()},
                failures=sum(check['difference'] is not None for check in checks),
                limitation='Each executor independently supplies physical raw reads, including selectors; predictions use no observed return/write values and compare full state plus ordered mixed hardware events.')


def main() -> bool:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('rom', type=Path)
    parser.add_argument('--oracle', type=Path)
    parser.add_argument('--compiled', type=Path)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--cases', type=Path, help='optional saved JSON input cases')
    args = parser.parse_args()
    report = verify(args.rom, args.oracle, args.compiled,
                    selected_cases=json.loads(args.cases.read_text()) if args.cases else None)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(dict(checks=len(report['checks']), failures=report['failures'], controls=report['controls'])))
    return bool(report['failures'])


if __name__ == '__main__':
    raise SystemExit(main())
