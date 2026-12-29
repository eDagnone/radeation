"""Predict ROM settings independently and compare actual callers on three executors.

Example: python -m tools.gcn_oracle.verify_atom_settings ROM --oracle ORIGINAL \
    --compiled DECOMPILED --report settings.json --artifacts runs --text settings.txt
"""
import argparse
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path

from radeation_cli.atombios.decompile import decompile_rom
from radeation_cli.atombios.descriptors import RawRange, decode_descriptors, target_visited
from radeation_cli.binary import BiosError, Image
from radeation_cli.atombios.capabilities import capability, recognize, supported
from radeation_cli.atombios.setting_expr import evaluate
from radeation_cli.atombios.clock_routines import routine_return, bind_reads, mode3_effects
from radeation_cli.atombios.setting_callers import caller_summaries
from radeation_cli.atombios.settings import (conditional_settings, explain_callers, explain_clock_callers,
                                             observe_setting_writes, observe_clock_writes, render_settings, render_clock_callers, validate_profile, invocation_ancestry)
from tools.gcn_oracle.generate_atom_descriptor_cases import generate_cases
from tools.gcn_oracle.verify_clock_routines import check_mode3_static
from tools.gcn_oracle.verify_atom_decompile import difference, execute, run_binary


def setting_cases(descriptors, data=None) -> list:
    """Real module callers and clock thresholds on both sides of every record."""
    cases = [c for c in generate_cases(descriptors) if '-caller-' in c['name']]
    block = next((d for d in descriptors.descriptors if d.id == 'memory-clock-patch'), None)
    if block:
        seen = set()
        for record in block.fields['data_records']:
            module, clock = record['module_id'], record['clock_range']
            for request in (max(0, clock - 1), clock, min(0xffffff, clock + 1)):
                if (module, request) in seen:
                    continue
                seen.add((module, request))
                for mode in (0, 1, 2):
                    if not supported(descriptors, 'table63-mode2' if mode == 2 else 'table63-mode01'):
                        continue
                    parameters = {'0': (mode << 24) | request, '1': request}
                    cases.append(dict(name=f'clock-mode{mode}-module-{module}-clock-{request}', table=63, seed=0,
                        source_sha256=descriptors.source_sha256,
                        inputs=dict(parameters=parameters, reads=[dict(domain='MMIO', address=0x5cd, values=[module << 16])]),
                        target_path=[63, 18], reason=f'table63 mode{mode}, clock record threshold boundary with synthetic module read'))
    if block and supported(descriptors, 'table63-mode2'):
        first = block.fields['data_records'][0]
        key, module = first['clock_range'], first['module_id']
        clocks = {0, 1, 0xffffff}
        for quotient in (4, 5, 8, 9, 35, 36, 37, 255, 256):
            boundary = (quotient * key + 7) // 8
            clocks.update(c for c in (boundary - 1, boundary, boundary + 1) if 0 <= c <= 0xffffff)
        for clock in sorted(clocks):
            cases.append(dict(name=f'mode2-conversion-clock-{clock}', table=63, seed=0,
                source_sha256=descriptors.source_sha256,
                inputs=dict(parameters={'0': 0x2000000 | clock, '1': key},
                    reads=[dict(domain='MMIO', address=0x5cd, values=[module << 16]),
                           dict(domain='MMIO', address=0x9de, values=[0, 0xffffffff, 0x10000, 0, 0])]),
                target_path=[63, 38], reason='independent selection/conversion clocks, quotient byte truncation, clamp and wholeword subtraction wrap'))
        for module in (0, 1, 2, 3, 127):
            for clock in (0, 1, 19999, 20000, 24999, 25000, 40000, 45000, 89999, 90000,
                          180000, 0x7fffff, 0xffffff):
                cases.append(dict(name=f'mode2-conversion-module-{module}-clock-{clock}', table=63, seed=0,
                    source_sha256=descriptors.source_sha256,
                    inputs=dict(parameters={'0': 0x2000000 | clock, '1': 40000},
                        reads=[dict(domain='MMIO', address=0x5cd, values=[module << 16]),
                               dict(domain='MMIO', address=0x9de, values=[0, 0xffffffff, 0x12340000, 0x80000000, 0])]),
                    target_path=[63, 18], reason='mode2 module/conversion-clock cross product with independent selection clock and fresh read values'))
    if supported(descriptors, 'table48-return'):
        summary = routine_return(descriptors)
        if summary.rows:
            selectors = {0, 1, 7, 8, 63, 64, 95, 96, 127}
            first_reads = {0, 16, 0xffffff, 0x3ffffff, ((1 << 32) // 2700) << 4,
                           (((1 << 32) // 2700) + 1) << 4}
            for selector in sorted(selectors):
                for first in sorted(first_reads):
                    cases.append(dict(name=f'table48-selector-{selector}-first-{first}', table=48, seed=0,
                        source_sha256=descriptors.source_sha256,
                        inputs=dict(reads=[dict(domain='MMIO', address=0x83, values=[first, selector << 8])]),
                        target_path=[48], reason='bounded lookup threshold and u32 product overflow boundary'))
        else:
            for test, divisor in ((0, 0), (0x100000, 0), (0x100000, 0x200000), (0x7f00000, 0x7f00000)):
                for first in (0, 16, 0x3ffffff):
                    cases.append(dict(name=f'table48-tahiti-{first}-{test}-{divisor}', table=48, seed=0,
                        inputs=dict(reads=[dict(domain='MMIO', address=0x182, values=[first]),
                            dict(domain='MMIO', address=0x180, values=[test, divisor])]), target_path=[48],
                        reason='fresh test and divisor reads, zero divisor and overflow'))
    if supported(descriptors, 'table63-mode3'):
        for branch in (0, 0x2000):
            cases.append(dict(name=f'clock-mode3-branch-{branch}', table=63, seed=0,
                inputs=dict(parameters={'0': 0x3000000}, reads=[dict(domain='MMIO', address=0xaec, values=[branch]),
                    dict(domain='MMIO', address=0xa92, values=[0, 0xffffffff, 0x12345678, 0x87654321, 0xabcdef12, 0x10203040]),
                    dict(domain='MMIO', address=0xa57, values=[0, 0xffffffff, 0x12345678, 0x87654321])]),
                target_path=[63, 59], reason='both mode3 branches with independent indirect and callee volatile reads'))
    if supported(descriptors, 'root-transport') and supported(descriptors, 'table48-return') and summary.rows:
        root0_prefix = None
        if data is not None:
            preparation = execute(data, decompile_rom(data).to_dict(), 0, 0, dict(parameters={'1': 0x08009c40},
                reads=[dict(domain='MMIO', address=0x5cd, values=[0]), dict(domain='MMIO', address=0xaf0, values=[0])]))
            target = next((e for e in preparation.entries if e['table'] == 48), None)
            if target:
                root0_prefix = [r['value'] for r in preparation.reads if r['domain'] == 'MMIO' and r['address'] == 0x83 and r['visit_index'] < target['visit_index']]
        for root in ((0, 11) if root0_prefix is not None else (11,)):
            for selector in (0, 1, 7, 8, 63, 64, 95, 96, 127):
                for first in (16, 0xffffff):
                    cases.append(dict(name=f'clock-return-root{root}-selector-{selector}-first-{first}', table=root, seed=0,
                        inputs=dict(parameters={'1' if root == 0 else '0': 0x08009c40},
                            reads=[dict(domain='MMIO', address=0x83, values=[*(root0_prefix if root == 0 else []), first, selector << 8]),
                                   *([dict(domain='MMIO', address=0x5cd, values=[0]),
                                      dict(domain='MMIO', address=0xaf0, values=[0])] if root == 0 else [])]),
                        target_path=[root, *([11] if root == 0 else []), 63, 38],
                        reason='real caller shift preserves root selection clock while table48 supplies mode2 conversion clock'))
    unique = {}
    for case in cases:
        key = (case['table'], case['seed'], json.dumps(case.get('inputs', {}), sort_keys=True))
        unique.setdefault(key, case)
    return list(unique.values())


def prediction_controls(expected, actual):
    """Corrupt predictions only; execution remains the same independent evidence."""
    if len(expected) < 2:
        return []
    controls = []
    for label, index in (('value', 4), ('address', 3)):
        altered = [list(w) for w in expected]
        altered[0][index] ^= 1
        controls.append(dict(mutation=f'predicted {label} XOR 1', rejected=difference(altered, actual) is not None))
    altered = list(expected)
    altered[0], altered[1] = altered[1], altered[0]
    controls.append(dict(mutation='swap first two predicted physical writes', rejected=difference(altered, actual) is not None))
    return controls


def compare_invocations(explanations, observed) -> list[dict]:
    if set(observed) != {e.call for e in explanations}:
        raise ValueError('observed and predicted table18 invocation IDs differ')
    return [dict(call=e.call, ancestry=e.ancestry, query=e.prediction.selection.query,
                 selected_record=e.prediction.selection.selected_record.rom_offset,
                 predicted_writes=len(e.prediction.physical_sequence()), observed_writes=len(observed[e.call]),
                 difference=difference(e.prediction.physical_sequence(), observed[e.call]))
            for e in explanations]


def check_static_callers(uses, result, explanations):
    """Require one contract for each full observed source callsite path."""
    entries = {e['call']: e for e in result.entries}
    checks = []
    for explanation in explanations:
        check = dict(call=explanation.call, status='match', difference=None,
            input_scope='observed entry PS0/PS1 and site-specific module read; selection request only')
        checks.append(check)
        if len(explanation.ancestry) < 2:
            check.update(status='inconclusive', diagnostic='root table18 has no caller contract')
            continue
        sites = []
        for (parent_call, parent_table), (child_call, child_table) in zip(
                explanation.ancestry, explanation.ancestry[1:]):
            child = entries[child_call]
            index = child['visit_index'] - 1
            visit = result.visits[index] if 0 <= index < len(result.visits) else None
            base = entries[parent_call].get('table_rom_offset')
            if visit is None or (visit['call'], visit['table']) != (parent_call, parent_table) or base is None:
                check.update(status='mismatch', difference='observed callsite source evidence is missing or inconsistent')
                break
            sites.append(dict(caller=parent_table, callee=child_table, offset=visit['offset'],
                              rom_offset=base + visit['offset']))
        check['callsites'] = sites
        if check['difference']:
            continue
        call, table = explanation.ancestry[-2]
        entry = entries[call]
        if entry['reg_block'] != 0:
            check.update(status='inconclusive', diagnostic='static caller assumption reg_block=0 is not satisfied')
            continue
        mode = entry['parameter0'] >> 24
        path = [t for _, t in explanation.ancestry]
        contract_mode = mode if mode in (1, 2, 3) else 0
        keys = ('caller', 'callee', 'offset', 'rom_offset')
        source_path = [tuple(s[k] for k in keys) for s in sites]
        candidates = [u for u in uses if u['path'] == path and
                      [tuple(s.get(k) for k in keys) for s in u['callsites']] == source_path and
                      (table in (30, 31) or not u.get('modes') or u['modes'] == (contract_mode,))]
        check['matching_contracts'] = len(candidates)
        if len(candidates) != 1:
            check.update(status='mismatch', difference=dict(expected_contracts=1, actual_contracts=len(candidates)),
                         diagnostic='missing or duplicate static caller contract for the observed source callsite path and mode')
            continue
        use = candidates[0]
        if use.get('selection_request') is None:
            check.update(status='inconclusive', diagnostic='static caller selection is unsupported',
                         unresolved=use.get('unsupported_reasons', ()))
            continue
        if entries[explanation.call]['data_block'] != use['data_block']:
            check.update(status='mismatch', difference='static caller data-block address differs from observed entry')
            continue
        root_call, root_table = explanation.ancestry[0]
        root_entry = entries[root_call]
        binding = {f'root{root_table}.PS0': root_entry['parameter0'],
                   f'root{root_table}.PS1': root_entry['parameter1']}
        site = use.get('module_read_site', 0x29 if table == 30 else 0x1b)
        read_table = use.get('module_read_table', table)
        read_call = call
        if read_table != table:
            expected_site = 0xc2 if table == 31 else 9
            children = []
            for child in result.entries:
                if child['table'] != read_table or not entry['visit_index'] < child['visit_index'] < entries[explanation.call]['visit_index']:
                    continue
                parent = result.visits[child['visit_index'] - 1]
                if (parent['call'], parent['table'], parent['offset']) == (call, table, expected_site):
                    children.append(child)
            child = (children[-1] if use.get('module_read_occurrence') else children[0]) if children else None
            read_call = child['call'] if child else None
        reads = [r for r in result.reads if r['offset'] == site and r['domain'] == 'MMIO'
                 and r['address'] == entry['reg_block'] + 0x5cd and result.visits[r['visit_index']]['call'] == read_call]
        if len(reads) != 1:
            check.update(status='mismatch', difference='missing or repeated caller module read')
            continue
        binding[f'{use["scope"]}.t{read_table}+{site:#x}.MMIO[0x5cd]'] = reads[0]['value']
        if use.get('iteration_input'):
            iteration = sum(v['call'] == call and v['table'] == 31 and v['offset'] == 0x10d
                for v in result.visits[entry['visit_index']:explanation.entry_visit_index - 1])
            if entry['parameter0'] & 0xffff != use['required_parent_low16'] or iteration >= use['iteration_count']:
                check.update(status='inconclusive', diagnostic='table31 loop contract entry/iteration assumption is not satisfied')
                continue
            binding[use['iteration_input']] = iteration
        returned = use.get('routine_return')
        if use.get('return_callsite_source') is not None and returned is None:
            check.update(status='mismatch', difference='missing source-linked table48 return summary')
            continue
        if returned:
            parent11 = next((c for c, t in explanation.ancestry if t == 11), None)
            candidates48 = []
            for child in result.entries:
                if child['table'] != 48 or not child['visit_index'] < entry['visit_index']:
                    continue
                visit = result.visits[child['visit_index'] - 1]
                if (visit['call'], visit['table'], visit['offset']) == (parent11, 11, 0x9a):
                    candidates48.append(child)
            if len(candidates48) != 1:
                check.update(status='mismatch', difference='missing or duplicate table48 return callsite')
                continue
            child = candidates48[0]
            source = use['return_callsite_source']
            parent_entry = entries[parent11]
            if (source.rom_offset != parent_entry['table_rom_offset'] + 0x9a or source.raw != '5230' or
                    child['parameter_base'] != parent_entry['parameter_base'] + use['return_parameter_shift_dwords']):
                check.update(status='mismatch', difference='table48 return source/parameter-shift evidence differs')
                continue
            observations = [(r['table'], r['offset'], r['address'], r['value']) for r in result.reads
                            if result.visits[r['visit_index']]['call'] == child['call'] and r['domain'] == 'MMIO']
            binding.update(bind_reads(returned, observations))
        known, expected = evaluate(use['selection_request'], binding)
        actual = entries[explanation.call]['parameter0']
        if use.get('conversion_clock') is not None:
            ck, cv = evaluate(use['conversion_clock'], binding)
            actual_clock = entry['parameter0'] & 0xffffff
            check['conversion_clock'] = dict(known_mask=ck, predicted=cv, observed=actual_clock, difference=difference(cv, actual_clock) if ck == 0xffffffff else None)
            if ck != 0xffffffff:
                check.update(status='inconclusive', diagnostic='conversion clock has unresolved independent inputs')
            elif check['conversion_clock']['difference']:
                check.update(status='mismatch', difference='independent conversion clock differs from entry PS0')
                continue
        check['known_mask'] = known
        if known != 0xffffffff:
            check.update(status='inconclusive', diagnostic='static caller selection inputs remain unresolved',
                         unresolved=use.get('unsupported_reasons', ()))
        else:
            check['difference'] = difference(expected, actual)
            if check['difference']:
                check['status'] = 'mismatch'
    return checks


def check_conversions(explanations, observer, result):
    frames = {f['call']: f for f in result.calls}
    checks = []
    for explanation in explanations:
        if explanation.mode != 2:
            continue
        match = recognize(63, bytes.fromhex(explanation.consumer_source.raw))
        if match.status != 'supported':
            raise ValueError('mode2 consumer is not structurally supported')
        delta = -0x3f if match.variant == 'tonga' else 0
        expected_sites = {s + delta for s in (0x9e, 0xaa, 0xb6, 0xc2, 0xce, 0xda, 0xe6, 0xf2, 0x105)}
        sites = [c.callsite for c in explanation.conversions]
        if len(sites) != 9 or set(sites) != expected_sites:
            raise ValueError('mode2 requires exactly nine distinct conversion predictions')
        entries = {}
        for entry in observer.entries:
            if entry['table'] != 38 or not entry['visit_index']:
                continue
            caller = observer.visits[entry['visit_index'] - 1]
            if caller['call'] == explanation.call:
                if caller['offset'] in entries:
                    raise ValueError('repeated mode2 conversion invocation at one callsite')
                entries[caller['offset']] = entry
        if set(entries) != expected_sites:
            raise ValueError('mode2 conversion invocation sites differ from audited callsites')
        for conversion in explanation.conversions:
            entry = entries.get(conversion.callsite)
            frame = frames.get(entry['call']) if entry else None
            parameter0 = dict(explanation.entry_context)['parameter0']
            expected = (parameter0 & 0xffffff) | (conversion.value << 24)
            actual = frame['parameters'][0] if frame else None
            checks.append(dict(call=entry['call'] if entry else None, callsite=conversion.callsite,
                predicted_byte=conversion.value, difference=difference(expected, actual),
                source='independent ROM/PS expression; table38 return frame is comparison evidence'))
    return checks


def check_routine_returns(descriptors, observer, result):
    checks = []
    frames = {f['call']: f for f in result.calls}
    for entry in observer.entries:
        if entry['table'] != 48:
            continue
        if not supported(descriptors, 'table48-return'):
            cap = capability(descriptors, 'table48-return')
            checks.append(dict(call=entry['call'], table=48, status='inconclusive', difference=None,
                context=[], write_difference=None,
                diagnostic=f'table48-return capability is unavailable: {cap.reason if cap else "absent"}'))
            continue
        summary = routine_return(descriptors, scope=f'call{entry["call"]}', reg_block=entry['reg_block'])
        observations = [(r['table'], r['offset'], r['address'], r['value']) for r in observer.reads
                        if observer.visits[r['visit_index']]['call'] == entry['call'] and r['domain'] == 'MMIO']
        bindings = bind_reads(summary, observations)
        known, value = evaluate(summary.expression, bindings)
        frame = frames.get(entry['call'])
        actual = frame['parameters'][0] if frame else None
        context = []
        for name, expression in summary.context_effects:
            mask, predicted = evaluate(expression, bindings)
            observed = frame['shared'].get(name) if frame else None
            context.append(dict(name=name, known_mask=mask, predicted=predicted,
                observed=observed, difference=difference(predicted, observed) if mask == 0xffffffff else None))
        expected_writes = [(w.table, w.table_offset, w.domain, w.address, evaluate(w.expression)[1]) for w in summary.writes]
        actual_writes = [tuple(w) for event, w in zip(result.write_events, result.writes) if event['call'] == entry['call']]
        checks.append(dict(call=entry['call'], table=48, source=asdict(summary.source),
            physical_writes=expected_writes, write_difference=difference(expected_writes, actual_writes),
            predicted=value, known_mask=known, actual=actual, status='match' if known == 0xffffffff else 'inconclusive',
            difference=difference(value, actual) if known == 0xffffffff else None,
            context=context, requirements=summary.requirements,
            input_scope='only site-specific raw volatile read evidence; return PS0 is comparison evidence'))
    return checks


def verify(rom, oracle, compiled, *, cases=None, profile=None, artifacts=None) -> tuple:
    data = rom.read_bytes()
    descriptors = decode_descriptors(data)
    if not any(supported(descriptors, name) for name in ('table18', 'table48-return', 'table63-mode3')):
        raise ValueError('ROM has no supported setting or clock routine capabilities')
    validate_profile(data, profile)
    source_hash = sha256(data).hexdigest()
    requests = setting_cases(descriptors, data) if cases is None else cases
    for case in requests:
        if case.get('source_sha256', source_hash) != source_hash:
            raise ValueError('case evidence belongs to another ROM')
    static_program = decompile_rom(data)
    program = static_program.to_dict()
    image = Image(data)
    command11 = None
    try:
        table11 = image.table('command', 11)
    except BiosError:
        pass
    else:
        raw11 = image.span(table11['offset'], table11['size'])
        command11 = RawRange(table11['offset'], len(raw11), raw11.hex(), sha256(raw11).hexdigest())
    static_uses = caller_summaries(descriptors, static_program.call_graph, {0, 5, 11, 30, 63}, command11=command11)
    if artifacts:
        artifacts.mkdir(parents=True, exist_ok=True)
    runs, controls, clock_controls, mode2_controls, annotation = [], [], [], [], []
    for case in requests:
        inputs = case.get('inputs', {})
        ir = execute(data, program, case['table'], case['seed'], inputs)
        reference, reference_meta = run_binary(oracle, rom, case['table'], case['seed'], inputs)
        rendered, compiled_meta = run_binary(compiled, rom, case['table'], case['seed'], inputs)
        results = dict(reference=reference, ir=ir, compiled=rendered)
        row = dict(case, status='match', executors={}, invocation_checks={}, clock_caller_checks={}, conversion_checks={}, return_checks={})
        for label, result in results.items():
            row['executors'][label] = dict(classification=result.classification, error=result.error,
                semantic_difference=difference(reference.semantic(), result.semantic()),
                visit_difference=difference(reference.visits, result.visits),
                target_visited=target_visited(result, case.get('target_path', [case['table']]), case.get('target_offset')))
        if any(r.classification != 'complete' for r in results.values()):
            row['status'] = 'inconclusive'
        elif any(x['semantic_difference'] or x['visit_difference'] or not x['target_visited'] for x in row['executors'].values()):
            row['status'] = 'mismatch'
        explanations = explain_callers(descriptors, ir, profile=profile) if supported(descriptors, 'table18') else ()
        clock_explanations = explain_clock_callers(descriptors, ir, explanations, profile=profile)
        expected_clock_calls = sorted(e['call'] for e in ir.entries if e['table'] == 63)
        explained_clock_calls = sorted(e.call for e in clock_explanations)
        row['clock_invocation_coverage'] = dict(expected=expected_clock_calls, explained=explained_clock_calls,
            difference=difference(expected_clock_calls, explained_clock_calls))
        if row['clock_invocation_coverage']['difference']:
            row['status'] = 'mismatch'
        row['mode3_static_checks'] = check_mode3_static(descriptors, static_uses, ir, command11=command11)
        if any(c['difference'] for c in row['mode3_static_checks']):
            row['status'] = 'mismatch'
        elif row['status'] != 'mismatch' and any(c['status'] == 'inconclusive' for c in row['mode3_static_checks']):
            row['status'] = 'inconclusive'
        row['static_caller_checks'] = check_static_callers(static_uses, ir, explanations)
        if any(c['difference'] for c in row['static_caller_checks']):
            row['status'] = 'mismatch'
        elif row['status'] != 'mismatch' and any(c['status'] == 'inconclusive' for c in row['static_caller_checks']):
            row['status'] = 'inconclusive'
        if not explanations and not clock_explanations and not any(e['table'] == 48 for e in ir.entries):
            if row['status'] != 'mismatch':
                row['status'] = 'inconclusive'
            row['diagnostic'] = 'no table18 invocation reached'
        for label, result in results.items():
            try:
                observed = observe_setting_writes(result)
                checks = compare_invocations(explanations, observed)
                frames = {f['call']: f for f in result.calls}
                for check, explanation in zip(checks, explanations):
                    selected = explanation.prediction.selection
                    if selected.query:
                        frame = frames.get(explanation.call)
                        check['query_pointer_matches'] = bool(frame and frame['shared']['data_block'] == selected.selected_record.rom_offset)
                    else:
                        check['nonempty_programming_target'] = bool(check['predicted_writes'])
                row['invocation_checks'][label] = checks
                if any(c['difference'] or not c.get('query_pointer_matches', True) or
                       not c.get('nonempty_programming_target', True) for c in checks):
                    row['status'] = 'mismatch'
                clock_observed = observe_clock_writes(result)
                clock_checks = []
                for explanation in clock_explanations:
                    expected = [(getattr(w, 'table', 63), w.table_offset, w.domain, w.address, w.value) for w in explanation.writes]
                    actual = clock_observed.get(explanation.call, [])
                    check = dict(call=explanation.call, selection_call=explanation.selection_call,
                        predicted_writes=len(expected), observed_writes=len(actual),
                        difference=difference(expected, actual), observed_read_inputs=True)
                    if explanation.mode == 3:
                        summary = explanation.effect_summary
                        canonical = mode3_effects(descriptors, scope=f'call{explanation.call}', reg_block=dict(explanation.entry_context)['reg_block'], profile=profile)
                        if summary is None or (summary.source, summary.condition_source, summary.condition, summary.indirect_methods) != (canonical.source, canonical.condition_source, canonical.condition, canonical.indirect_methods):
                            raise ValueError('missing or altered mode3 source/branch/IIO explanation')
                        if [(w.table, w.table_offset, w.source, w.callsite_path) for w in explanation.writes] != [(w.table, w.table_offset, w.source, w.callsite_path) for w in canonical.writes]:
                            raise ValueError('mode3 ordered instruction/callsite sources differ')
                        frames_by_call = {f['call']: f for f in result.calls}
                        frame = frames_by_call.get(explanation.call)
                        ancestry = invocation_ancestry(ir)
                        descendants = {call for call, path in ancestry.items() if (explanation.call, 63) in path}
                        binding = bind_reads(canonical, [(r['table'], r['offset'], r['address'], r['value']) for r in ir.reads
                            if ir.visits[r['visit_index']]['call'] in descendants and r['domain'] == 'MMIO'])
                        check['context'] = []
                        for name, expression in canonical.context_effects:
                            known, predicted = evaluate(expression, binding)
                            observed_context = frame['shared'][name] if frame else None
                            check['context'].append(dict(name=name, known_mask=known, predicted=predicted, observed=observed_context,
                                difference=difference(predicted, observed_context) if known == 0xffffffff else None))
                        if any(c['difference'] for c in check['context']):
                            row['status'] = 'mismatch'
                    if explanation.mode not in (2, 3) and recognize(63, bytes.fromhex(explanation.consumer_source.raw)).variant == 'tonga':
                        selected = next(e for e in explanations if e.call == explanation.selection_call)
                        combined_expected = selected.prediction.physical_sequence() + expected
                        combined_actual = [tuple(write) for event, write in zip(result.write_events, result.writes)
                            if event['call'] in (explanation.call, explanation.selection_call)]
                        check['programming_then_caller_difference'] = difference(combined_expected, combined_actual)
                        if check['programming_then_caller_difference']:
                            row['status'] = 'mismatch'
                    clock_checks.append(check)
                    if check['difference'] or not expected or any(w[-1] is None for w in expected):
                        row['status'] = 'mismatch'
                    if not clock_controls:
                        clock_controls = prediction_controls(expected, actual)
                    if explanation.mode == 2 and not mode2_controls:
                        mode2_controls = prediction_controls(expected, actual)
                row['clock_caller_checks'][label] = clock_checks
                row['return_checks'][label] = check_routine_returns(descriptors, ir, result)
                for check in row['return_checks'][label]:
                    if check['difference'] or check['write_difference'] or any(c['difference'] for c in check['context']):
                        row['status'] = 'mismatch'
                    elif check['status'] == 'inconclusive' and row['status'] != 'mismatch':
                        row['status'] = 'inconclusive'
                row['conversion_checks'][label] = check_conversions(clock_explanations, ir, result)
                if any(c['difference'] for c in row['conversion_checks'][label]):
                    row['status'] = 'mismatch'
                if not controls:
                    for explanation in explanations:
                        expected = explanation.prediction.physical_sequence()
                        if expected:
                            controls = prediction_controls(expected, observed[explanation.call])
                            break
            except ValueError as error:
                row.update(status='mismatch', diagnostic=str(error))
        row['prediction_input_scope'] = 'observed IR call-entry context; payload/selection modeled independently from ROM; all executors must agree on semantic state and instruction visits'
        row['reference'], row['compiled'] = reference_meta, compiled_meta
        row['explanations'] = [asdict(e) for e in explanations]
        row['clock_explanations'] = [asdict(e) for e in clock_explanations]
        modeled = {e.call for e in clock_explanations}
        parents = {e['call'] for e in ir.entries if e['table'] == 63}
        row['unmodeled_clock_calls'] = [dict(call=e['call'], mode=e['parameter0'] >> 24,
            reason='mode3 bypasses descriptor selection' if e['parameter0'] >> 24 == 3 else 'selecting clock invocation is missing its prediction')
            for e in ir.entries if e['call'] in parents - modeled]
        annotation.append(f'/* Case {case["name"]}; status {row["status"]} */\n' + render_settings(explanations) + '\n' + render_clock_callers(clock_explanations))
        if artifacts:
            path = artifacts / (case['name'] + '.json')
            path.write_text(json.dumps(dict(case=case, **{k: r.to_dict() for k, r in results.items()}), separators=(',', ':')) + '\n')
            row['artifact'] = str(path)
        runs.append(row)
    comparable = bool(runs) and all(r['status'] == 'match' for r in runs)
    selections = [e for r in runs for e in r['explanations']]
    clocks = [e for r in runs for e in r['clock_explanations']]
    coverage = dict(table18_invocations=len(selections),
        table18_programming_invocations=sum(not e['prediction']['selection']['query'] for e in selections),
        table18_query_invocations=sum(e['prediction']['selection']['query'] for e in selections),
        table18_physical_writes=sum(len(w['physical_writes']) for e in selections for w in e['prediction']['writes']),
        clock_payload_invocations=len(clocks), clock_payload_writes=sum(len(e['writes']) for e in clocks),
        mode2_invocations=sum(e['mode'] == 2 for e in clocks),
        conversion_checks=sum(len(r['conversion_checks'].get('ir', [])) for r in runs),
        static_caller_checks=sum(len(r['static_caller_checks']) for r in runs),
        clock_record_offsets_by_mode={str(mode): sorted({e['selection']['selected_record']['rom_offset']
            for e in clocks if e['mode'] == mode}) for mode in (0, 1, 2)},
        unmodeled_clock_invocations=sum(len(r['unmodeled_clock_calls']) for r in runs),
        unsupported_mode3_invocations=sum(e['mode'] == 3 for r in runs for e in r['unmodeled_clock_calls']),
        unmodeled_selecting_clock_invocations=sum(e['mode'] != 3 for r in runs for e in r['unmodeled_clock_calls']),
        clock_record_offsets=sorted({e['selection']['selected_record']['rom_offset'] for e in clocks if e['selection'] is not None}),
        mode3_invocations=sum(e['mode'] == 3 for e in clocks),
        routine_return_checks=sum(len(r['return_checks'].get('ir', [])) for r in runs))
    controls_pass = not any(e['prediction']['writes'] for e in selections) or len(controls) == 3 and all(c['rejected'] for c in controls)
    clock_controls_pass = not clocks or len(clock_controls) == 3 and all(c['rejected'] for c in clock_controls)
    report = dict(schema='atombios-settings-verification-v1', source_sha256=source_hash,
        oracle_sha256=sha256(oracle.read_bytes()).hexdigest(), compiled_sha256=sha256(compiled.read_bytes()).hexdigest(),
        profile_sha256=sha256(json.dumps(profile, sort_keys=True).encode()).hexdigest() if profile else None,
        all_match=comparable, runs=runs, negative_controls=controls,
        all_negative_controls_rejected=controls_pass and clock_controls_pass and
            (not coverage['mode2_invocations'] or len(mode2_controls) == 3 and all(c['rejected'] for c in mode2_controls)),
        mode2_negative_controls=mode2_controls,
        clock_negative_controls=clock_controls, coverage=coverage,
        conditional_settings=[asdict(s) for s in conditional_settings(descriptors, profile=profile)] if supported(descriptors, 'table18') else [],
        limits='Deterministic mock IO only. Call-entry and volatile read inputs are observed IR evidence. '
               'Payloads, selections and mode2 conversions evaluate static expressions independently. Mode3 includes ordered physical IIO effects and the table59 descendant. Table48 returns bind only raw reads. '
               'No final hardware state or hardware support is established; original failure evidence is unchanged.')
    return report, '\n\n'.join(annotation)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('rom', type=Path)
    parser.add_argument('--oracle', type=Path, required=True)
    parser.add_argument('--compiled', type=Path, required=True)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--artifacts', type=Path)
    parser.add_argument('--text', type=Path)
    parser.add_argument('--cases', type=Path)
    parser.add_argument('--profile', type=Path)
    args = parser.parse_args(argv)
    try:
        document = json.loads(args.cases.read_text()) if args.cases else None
        if document and document.get('source_sha256', sha256(args.rom.read_bytes()).hexdigest()) != sha256(args.rom.read_bytes()).hexdigest():
            parser.error('case document belongs to another ROM')
        cases = document['cases'] if document else None
        profile = json.loads(args.profile.read_text()) if args.profile else None
        report, text = verify(args.rom, args.oracle, args.compiled, cases=cases, profile=profile, artifacts=args.artifacts)
    except (ValueError, OSError) as error:
        parser.error(str(error))
    args.report.write_text(json.dumps(report, indent=2) + '\n')
    if args.text:
        args.text.write_text(text + '\n')
    print(json.dumps(dict(all_match=report['all_match'], runs=len(report['runs']),
                         negative_controls_rejected=report['all_negative_controls_rejected'])))
    return 0 if report['all_match'] and report['all_negative_controls_rejected'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
