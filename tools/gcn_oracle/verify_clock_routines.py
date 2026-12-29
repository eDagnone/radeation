"""Verify mode3 static contracts against observed call and read evidence."""
from dataclasses import asdict

from radeation_cli.atombios.capabilities import supported
from radeation_cli.atombios.clock_routines import bind_reads
from radeation_cli.atombios.setting_callers import mode3_caller_contract
from radeation_cli.atombios.setting_expr import evaluate
from tools.gcn_oracle.verify_atom_decompile import difference


def check_mode3_static(report, uses, observer, *, command11=None):
    """Require exactly one complete contract for every observed mode3 entry."""
    entries = {entry['call']: entry for entry in observer.entries}
    checks = []
    for entry in observer.entries:
        if entry['table'] != 63 or entry['parameter0'] >> 24 != 3:
            continue
        check = dict(call=entry['call'], status='match', difference=None)
        checks.append(check)
        if not supported(report, 'table63-mode3'):
            check.update(status='inconclusive', diagnostic='table63-mode3 capability is unavailable')
            continue
        chain, sites, ancestors, cursor = [63], [], [entry], entry
        while cursor['visit_index']:
            visit = observer.visits[cursor['visit_index'] - 1]
            parent = entries[visit['call']]
            sites.insert(0, dict(caller=parent['table'], callee=cursor['table'],
                offset=visit['offset'], rom_offset=parent['table_rom_offset'] + visit['offset']))
            chain.insert(0, parent['table'])
            ancestors.insert(0, parent)
            cursor = parent
        keys = ('caller', 'callee', 'offset', 'rom_offset')
        identity = [tuple(site[k] for k in keys) for site in sites]
        contracts = [use for use in uses if use.get('modes') == (3,) and use.get('path') == chain
                     and [tuple(site.get(k) for k in keys) for site in use.get('callsites', ())] == identity]
        check['matching_contracts'] = len(contracts)
        if len(contracts) != 1:
            check.update(status='mismatch', difference=dict(expected_contracts=1, actual_contracts=len(contracts)))
            continue
        canonical = mode3_caller_contract(report, chain, sites, command11=command11)
        if canonical is None:
            check.update(status='inconclusive', diagnostic='mode3 ancestor parameter transport is unsupported')
            continue
        contract = contracts[0]
        mismatch = next((dict(path=key, diagnostic='mode3 static source/transport contract differs')
                         for key in canonical if key != 'callsites' and canonical[key] != contract.get(key)), None)
        summary = canonical['mode3']
        mismatch = mismatch or difference(summary.source.rom_offset, entry['table_rom_offset'], 'mode3_entry_source')
        children = [child for child in observer.entries if child['visit_index'] and
                    observer.visits[child['visit_index'] - 1]['call'] == entry['call']]
        callee = next(c.command for c in report.consumers if c.table == 59)
        expected_site = summary.writes[-1].callsite_path[0].rom_offset - summary.source.rom_offset
        expected_children = [(59, expected_site, callee.rom_offset,
                              entry['parameter_base'] + (bytes.fromhex(summary.source.raw)[5] & 127) // 4)]
        observed_children = [(child['table'], observer.visits[child['visit_index'] - 1]['offset'],
                              child['table_rom_offset'], child['parameter_base']) for child in children]
        mismatch = mismatch or difference(expected_children, observed_children, 'descendant_calls')
        root = ancestors[0]
        bindings = {f'root{root["table"]}.PS0': root['parameter0'],
                    f'root{root["table"]}.PS1': root['parameter1']}
        transport_checks = []
        for index, (parent, child) in enumerate(zip(ancestors, ancestors[1:])):
            source = canonical['transport_sources'][index]
            shift = canonical['parameter_shifts_dwords'][index]
            known, predicted = evaluate(canonical['entry_parameters'][index], bindings)
            expected = (source.rom_offset, parent['parameter_base'] + shift, predicted & known)
            observed = (parent['table_rom_offset'], child['parameter_base'], child['parameter0'] & known)
            found = difference(expected, observed, f'parameter_transport[{index}]')
            transport_checks.append(dict(known_mask=known, predicted=predicted, difference=found))
            mismatch = mismatch or found
        # Bind the supplied expression only after all its source/transport fields match.
        if mismatch is None:
            calls = {entry['call'], *(child['call'] for child in children)}
            bindings = bind_reads(contract['mode3'], [(read['table'], read['offset'], read['address'], read['value'])
                for read in observer.reads if observer.visits[read['visit_index']]['call'] in calls and read['domain'] == 'MMIO'])
            values = [evaluate(effect.expression, bindings) for effect in contract['mode3'].writes]
            if any(known != 0xffffffff for known, _ in values):
                mismatch = 'mode3 static effects have unresolved raw read inputs'
            else:
                predicted = [(effect.table, effect.table_offset, effect.domain, effect.address, value)
                             for effect, (_, value) in zip(contract['mode3'].writes, values)]
                observed = [tuple(write) for event, write in zip(observer.write_events, observer.writes) if event['call'] in calls]
                mismatch = difference(predicted, observed, 'physical_writes')
        check.update(status='mismatch' if mismatch else 'match', difference=mismatch,
                     parameter_transport=transport_checks, source=asdict(summary.source))
    return checks
