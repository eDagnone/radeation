"""Compare complete semantic state of Linux ATOM, lifted IR, and rendered C.

The opt-in JSONL oracle records initialized semantic fields, never C addresses or
padding. Failed reference runs stay inconclusive even if another input succeeds.
"""
import argparse
import copy
from collections.abc import Iterable, Sequence
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import subprocess

from tools.gcn_oracle.execute_atom_ir import ExecutionResult, Machine, RAW_HARDWARE_CAPABILITY
from radeation_cli.atombios.descriptors import assess_inputs, decode_descriptors, stop_reason, target_visited


SCHEMA = 'atombios-execution-v1'


def parse_trace(text: str) -> list[tuple[int, int, str, int, int]]:
    return [tuple([int(t), int(o), d, int(a, 16), int(v, 16)])
            for t, o, d, a, v in (line.split() for line in text.splitlines() if not line.startswith('@'))]


def parse_execution(text: str, returncode: int = 0, diagnostic: str = '') -> ExecutionResult:
    result = ExecutionResult(writes=parse_trace(text))
    schemas = []
    write_index = 0
    hardware_writes = []
    active_calls, seen_calls = [], set()
    for line in text.splitlines():
        if not line.startswith('@'):
            if result.visits:
                result.write_events.append(dict(visit_index=len(result.visits) - 1,
                    call=result.visits[-1]['call'], write_index=write_index))
            write_index += 1
            continue
        record = json.loads(line[1:])
        kind = record.pop('kind')
        if kind == 'schema':
            schemas.append(record['schema'])
            result.capabilities = record.get('capabilities', [])
            if not isinstance(result.capabilities, list) or any(not isinstance(c, str) for c in result.capabilities):
                raise ValueError('invalid capabilities')
        elif kind == 'visit':
            if record['call'] not in seen_calls:
                seen_calls.add(record['call'])
                active_calls.append(record['call'])
            elif not active_calls or active_calls[-1] != record['call']:
                raise ValueError('visit outside active invocation')
            result.visits.append(record)
        elif kind == 'return':
            result.calls.append(record)
            if active_calls and active_calls[-1] == record['call']:
                active_calls.pop()
        elif kind == 'hardware':
            if RAW_HARDWARE_CAPABILITY not in result.capabilities:
                raise ValueError('hardware event without declared capability')
            required = {'event', 'sequence', 'visit_index', 'call', 'parent_call',
                        'table', 'offset', 'domain', 'address', 'value'}
            if set(record) != required or record['event'] not in ('read', 'write'):
                raise ValueError('invalid hardware event fields')
            if record['domain'] not in ('MMIO', 'PLL', 'MC'):
                raise ValueError('invalid hardware domain')
            if any(type(record[k]) is not int or record[k] < 0 for k in required - {'event', 'domain'}):
                raise ValueError('invalid unsigned hardware field')
            if record['value'] > 0xffffffff or record['address'] > 0xffffffff:
                raise ValueError('hardware value/address outside uint32')
            if record['sequence'] != len(result.hardware_events):
                raise ValueError('hardware sequence discontinuity')
            if not result.visits or record['visit_index'] != len(result.visits) - 1:
                raise ValueError('hardware event outside current visit')
            visit = result.visits[-1]
            if any(record[k] != visit[k] for k in ('call', 'table', 'offset')):
                raise ValueError('hardware site does not match current visit')
            parent = active_calls[-2] if len(active_calls) > 1 else 0
            if not active_calls or record['call'] != active_calls[-1] or record['parent_call'] != parent:
                raise ValueError('hardware invocation does not match current frame')
            result.hardware_events.append(record)
            if record['event'] == 'read':
                result.physical_reads.append(record.copy())
                if not (record['domain'] == 'MMIO' and 0x80 <= record['address'] <= 0x8e and record['address'] % 2 == 0):
                    result.reads.append({k: record[k] for k in ('visit_index', 'table', 'offset', 'domain', 'address', 'value')})
            else:
                hardware_writes.append(tuple(record[k] for k in ('table', 'offset', 'domain', 'address', 'value')))
        elif kind == 'final':
            if result.final is not None:
                raise ValueError('duplicate final snapshot')
            result.final = record
        else:
            raise ValueError(f'unknown state record {kind}')
    if schemas != [SCHEMA]:
        raise ValueError('missing or incompatible execution schema')
    if RAW_HARDWARE_CAPABILITY in result.capabilities and hardware_writes != result.writes:
        raise ValueError('hardware writes disagree with legacy write trace')
    if returncode or result.final is None:
        result.error = diagnostic or 'missing final snapshot'
        result.classification = ('undefined-behavior' if 'runtime error:' in diagnostic else
                                 'truncated' if returncode == 4 else 'inconclusive')
    return result


def execute(data: bytes, program: dict, table: int, seed: int, inputs: dict | None = None) -> ExecutionResult:
    machine = Machine(data, program, seed, inputs=inputs)
    try:
        machine.call(table)
        return machine.result()
    except (ValueError, KeyError, IndexError, ZeroDivisionError) as error:
        return machine.result(f'{type(error).__name__}: {error}')


def input_arguments(inputs: dict) -> list[str]:
    args = [f'{int(index)}={value}' for index, value in inputs.get('parameters', {}).items()]
    args.extend(f'--read={r["domain"]}:{r["address"]}=' + ','.join(map(str, r['values']))
                for r in inputs.get('reads', []))
    return args


def run_binary(executable: Path, rom: Path, table: int, seed: int, inputs: dict) -> tuple[ExecutionResult, dict]:
    command = [str(executable.resolve()), str(rom.resolve()), str(table), str(seed), '--state', *input_arguments(inputs)]
    try:
        process = subprocess.run(command, capture_output=True, text=True, timeout=10)
    except subprocess.TimeoutExpired:
        return ExecutionResult(error='process timeout', classification='truncated'), dict(command=command, exit=None)
    try:
        result = parse_execution(process.stdout, process.returncode, process.stderr.strip())
    except (ValueError, KeyError) as error:
        result = ExecutionResult(error=f'invalid protocol: {error}', classification='inconclusive')
    metadata = dict(command=command, exit=process.returncode, diagnostic=process.stderr.strip(),
                    output_sha256=hashlib.sha256(process.stdout.encode()).hexdigest())
    return result, metadata


def difference(expected: object, actual: object, path: str = '') -> dict | None:
    """First semantic difference, including absent values and length changes."""
    if isinstance(expected, dict) and isinstance(actual, dict):
        for key in sorted(expected.keys() | actual.keys()):
            child = f'{path}.{key}' if path else key
            if key not in expected or key not in actual:
                return dict(path=child, reference=expected.get(key), actual=actual.get(key))
            found = difference(expected[key], actual[key], child)
            if found:
                return found
    elif isinstance(expected, (list, tuple)) and isinstance(actual, (list, tuple)):
        for i, (left, right) in enumerate(zip(expected, actual)):
            found = difference(left, right, f'{path}[{i}]')
            if found:
                return found
        if len(expected) != len(actual):
            return dict(path=f'{path}.length', reference=len(expected), actual=len(actual))
    elif expected != actual:
        return dict(path=path, reference=expected, actual=actual)
    return None


def read_capable(result: ExecutionResult) -> bool:
    return RAW_HARDWARE_CAPABILITY in result.capabilities


def execution_difference(expected: ExecutionResult, actual: ExecutionResult,
                         require_reads: bool = False) -> dict | None:
    """Compare legacy semantic state plus independently observed physical IO.

    A v1 oracle without the capability still supports legacy state verification;
    callers must opt into require_reads to make absent read evidence a failure.
    """
    found = difference(expected.semantic(), actual.semantic())
    if found:
        return found
    if require_reads and not (read_capable(expected) and read_capable(actual)):
        return dict(path='capabilities.raw-hardware-events-v1',
                    reference=read_capable(expected), actual=read_capable(actual))
    if read_capable(expected) and read_capable(actual):
        return difference(expected.hardware_events, actual.hardware_events, 'hardware_events')
    return None


def edges(result: ExecutionResult) -> set[tuple[int, int, int]]:
    previous, found = {}, set()
    for visit in result.visits:
        call, table, offset = visit['call'], visit['table'], visit['offset']
        if call in previous:
            found.add((table, previous[call], offset))
        previous[call] = offset
    return found


def control_checks(result: ExecutionResult) -> list[dict]:
    controls = []
    if result.final is None:
        return controls
    for field in ('parameters', 'scratch', 'selectors'):
        changed = copy.deepcopy(result)
        changed.final[field][0] ^= 1
        controls.append(dict(field=f'final.{field}[0]', rejected=difference(result.semantic(), changed.semantic()) is not None))
    changed = copy.deepcopy(result)
    changed.final['shared']['shift'] ^= 1
    controls.append(dict(field='final.shared.shift', rejected=difference(result.semantic(), changed.semantic()) is not None))
    for i, frame in enumerate(result.calls):
        if frame['workspace']:
            changed = copy.deepcopy(result)
            changed.calls[i]['workspace'][0] ^= 1
            controls.append(dict(field=f'calls[{i}].workspace[0]', rejected=difference(result.semantic(), changed.semantic()) is not None))
            break
    return controls


def executed_state_control(data: bytes, program: dict, table: int, seed: int,
                           inputs: dict, reference: ExecutionResult) -> dict | None:
    """Run a corrupted semantic program whose hardware writes remain identical."""
    changed = copy.deepcopy(program)
    function = next(f for f in changed['functions'] if f['table']['index'] == table)
    blocks = [b for b in function['blocks'] if b['terminator']['kind'] == 'return']
    for block in blocks:
        source = block['instructions'][-1]
        target = dict(kind='variable', value='ctx.shift', args=[], bits=8)
        value = dict(kind='constant', value=reference.final['shared']['shift'] ^ 1, args=[], bits=8)
        block['operations'].append(dict(kind='assign', source=source, target=target, value=value))
    actual = execute(data, changed, table, seed, inputs)
    found = difference(reference.semantic(), actual.semantic())
    if actual.error is None and actual.writes == reference.writes and found:
        return dict(table=table, seed=seed, inputs=inputs, mutation='assign ctx.shift XOR 1 before root return',
                    hardware_writes_unchanged=True, rejected=True, first_difference=found)
    return None


def verify(rom: Path, oracle: Path, program: dict, tables: Sequence[int], seeds: Iterable[int],
           compiled: Path | None = None, cases: Iterable[dict] | None = None,
           artifacts: Path | None = None, require_reads: bool = False) -> dict:
    data = rom.read_bytes()
    descriptors = decode_descriptors(data)
    runs, controls, executed_control = [], [], None
    baseline_edges, baseline_verified_edges, targeted_edges = set(), set(), set()
    requests = [dict(name=f'baseline-t{t}-s{s}', cohort='baseline', table=t, seed=s, inputs={})
                for s in seeds for t in tables]
    requests.extend(dict(case, cohort='targeted') for case in (cases or []))
    source_hash = descriptors.source_sha256
    for case in requests:
        if case.get('source_sha256', source_hash) != source_hash:
            raise ValueError(f'case {case["name"]} descriptor evidence belongs to another ROM')
    if artifacts:
        artifacts.mkdir(parents=True, exist_ok=True)
    for case in requests:
        table, seed, inputs = case['table'], case['seed'], case.get('inputs', {})
        actual = execute(data, program, table, seed, inputs)
        reference, reference_meta = run_binary(oracle, rom, table, seed, inputs)
        rendered, rendered_meta = run_binary(compiled, rom, table, seed, inputs) if compiled else (None, None)
        row = dict(case, reference=reference_meta, reference_classification=reference.classification,
                   ir_classification=actual.classification, ir_error=actual.error,
                   reference_writes=len(reference.writes), ir_writes=len(actual.writes))
        row['input_assessment'] = asdict(assess_inputs(descriptors, actual, reference))
        row['reference_stop'] = asdict(stop_reason(reference))
        participants = [reference, actual] + ([rendered] if rendered else [])
        row['read_verification'] = ('available' if all(map(read_capable, participants)) else 'unavailable')
        row['physical_read_counts'] = dict(reference=len(reference.physical_reads) if read_capable(reference) else None,
                                          ir=len(actual.physical_reads),
                                          compiled=len(rendered.physical_reads) if rendered and read_capable(rendered) else None)
        if case.get('target_path'):
            path, offset = case['target_path'], case.get('target_offset')
            row['target_visitation'] = dict(reference=target_visited(reference, path, offset),
                                           ir=target_visited(actual, path, offset))
            if rendered:
                row['target_visitation']['compiled'] = target_visited(rendered, path, offset)
        if case['cohort'] == 'baseline':
            baseline_edges.update(edges(reference))
        if reference.classification != 'complete':
            row.update(status='inconclusive', reason=reference.error)
            for label, observed in (('ir', actual), ('compiled', rendered)):
                if observed is None:
                    continue
                prefix_diff = difference(reference.writes, observed.writes[:len(reference.writes)])
                visit_diff = difference(reference.visits, observed.visits[:len(reference.visits)])
                call_diff = difference(reference.calls, observed.calls[:len(reference.calls)])
                row[f'{label}_prefix_difference'] = prefix_diff
                row[f'{label}_prefix_visit_difference'] = visit_diff
                row[f'{label}_prefix_call_difference'] = call_diff
                hardware_diff = (difference(reference.hardware_events, observed.hardware_events[:len(reference.hardware_events)], 'hardware_events')
                                 if read_capable(reference) and read_capable(observed) else None)
                row[f'{label}_prefix_hardware_difference'] = hardware_diff
                if prefix_diff or visit_diff or call_diff or hardware_diff:
                    row.update(status='mismatch', reason='observable difference before the reference stopped')
        else:
            first = execution_difference(reference, actual, require_reads)
            visits = difference(reference.visits, actual.visits)
            row.update(status='match' if first is None and actual.error is None and visits is None else 'mismatch',
                       first_difference=first, visit_difference=visits)
            if rendered:
                rendered_diff = execution_difference(reference, rendered, require_reads)
                row.update(compiled=rendered_meta, compiled_classification=rendered.classification,
                           compiled_difference=rendered_diff,
                           compiled_visit_difference=difference(reference.visits, rendered.visits))
                if rendered.error or rendered_diff or row['compiled_visit_difference']:
                    row['status'] = 'mismatch'
            if row['status'] == 'match' and not all(row.get('target_visitation', {}).values()):
                row.update(status='inconclusive', reason='requested target invocation was not visited')
            if executed_control is None and row['status'] == 'match':
                executed_control = executed_state_control(data, program, table, seed, inputs, reference)
            if not controls or len(controls) < 5:
                candidate = control_checks(reference)
                if len(candidate) > len(controls):
                    controls = candidate
            if row['status'] == 'match':
                (baseline_verified_edges if case['cohort'] == 'baseline' else targeted_edges).update(edges(reference))
        if rendered and 'compiled' not in row:
            row.update(compiled=rendered_meta, compiled_classification=rendered.classification)
        if require_reads and row['read_verification'] == 'unavailable':
            row.update(status='mismatch', reason='required raw hardware read capability is unavailable')
        row['supported_input_match'] = (row['status'] == 'match' and
            row['input_assessment']['classification'] == 'satisfies-observed-requirements')
        if artifacts:
            payload = dict(reference=reference.to_dict(), ir=actual.to_dict(),
                           compiled=rendered.to_dict() if rendered else None)
            path = artifacts / (case['name'] + '.json')
            path.write_text(json.dumps(payload, separators=(',', ':')) + '\n')
            row['artifact'] = str(path)
        runs.append(row)
    comparable = [r for r in runs if r['status'] != 'inconclusive']
    conditional = {(f['table']['index'], b['terminator']['source']['table_offset'])
                   for f in program['functions'] for b in f['blocks']
                   if b['terminator']['kind'] in ('branch', 'switch')}
    branch_edges = lambda es: sorted(e for e in es if e[:2] in conditional)
    return dict(schema='atombios-decompiler-verification-v2', execution_schema=SCHEMA,
                required_read_capability=RAW_HARDWARE_CAPABILITY if require_reads else None,
                all_reads_verified=bool(runs) and all(r['read_verification'] == 'available' and r['status'] == 'match' for r in runs),
                source_sha256=hashlib.sha256(data).hexdigest(),
                oracle_sha256=hashlib.sha256(oracle.read_bytes()).hexdigest(),
                ir_sha256=hashlib.sha256(json.dumps(program, sort_keys=True).encode()).hexdigest(),
                all_comparable_match=bool(comparable) and all(r['status'] == 'match' for r in comparable),
                compiled_sha256=hashlib.sha256(compiled.read_bytes()).hexdigest() if compiled else None,
                whole_firmware_verified=False,
                coverage_policy='Conditional edges keyed by logical table index and source/target offsets, reconstructed within each invocation. '
                                'baseline_edges includes prefixes of inconclusive runs; baseline_verified_edges includes completed matches only. '
                                'added_edges are previously unobserved; added_verified_edges are newly verified complete-path edges.',
                descriptor_applicability=descriptors.applicability,
                all_targets_visited=all(all(r.get('target_visitation', {}).values()) for r in runs),
                runs=runs, negative_controls=controls, executed_state_control=executed_control,
                coverage=dict(baseline_edges=branch_edges(baseline_edges),
                              baseline_verified_edges=branch_edges(baseline_verified_edges),
                              targeted_edges=branch_edges(targeted_edges),
                              added_edges=branch_edges(targeted_edges - baseline_edges),
                              added_verified_edges=branch_edges(targeted_edges - baseline_verified_edges)),
                limits='Initialized semantic state, per-call workspace/parameters/shared state, ordered writes and instruction visits under deterministic mock IO. '
                       'Physical reads and mixed IO order are verified only when every participant declares raw-hardware-events-v1. '
                       'Undefined behavior and bounded execution remain inconclusive. Native firmware and real hardware are not verified.')


def main() -> int:
    from radeation_cli.atombios.decompile import decompile_rom
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('rom', type=Path)
    parser.add_argument('--oracle', type=Path, required=True)
    parser.add_argument('--compiled', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--artifacts', type=Path)
    parser.add_argument('--require-reads', action='store_true', help='require independent physical read events from every executor')
    parser.add_argument('--cases', type=Path)
    parser.add_argument('--table', action='append', type=int)
    parser.add_argument('--seed', action='append', type=lambda x: int(x, 0))
    args = parser.parse_args()
    program = decompile_rom(args.rom.read_bytes()).to_dict()
    tables = args.table or [f['table']['index'] for f in program['functions']]
    document = json.loads(args.cases.read_text()) if args.cases else {}
    if document.get('source_sha256', hashlib.sha256(args.rom.read_bytes()).hexdigest()) != hashlib.sha256(args.rom.read_bytes()).hexdigest():
        parser.error('case document descriptor evidence belongs to another ROM')
    cases = document.get('cases', [])
    report = verify(args.rom, args.oracle, program, tables, args.seed or [0], args.compiled, cases, args.artifacts, args.require_reads)
    args.output.write_text(json.dumps(report, indent=2) + '\n')
    return 0 if (not args.require_reads or report['all_reads_verified']) and report['all_comparable_match'] and report['all_targets_visited'] and report['executed_state_control'] and report['negative_controls'] and all(c['rejected'] for c in report['negative_controls']) else 1


if __name__ == '__main__':
    raise SystemExit(main())
