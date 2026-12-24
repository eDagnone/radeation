"""Bounded, structurally audited caller contracts for independent setting expressions."""
from hashlib import sha256

from .atom_ir import constant, variable
from .atom_settings import _range
from .atom_clock_routines import routine_return, render_routine, mode3_effects, instruction_source
from .atom_capabilities import capability, recognize, require, supported
from .setting_expr import choose, low, op, render, rom_word, variables

CALLER11_SHA256 = '4ac38c1d83fb47d85dde9fbb89e37325a0527a2099478bf933d00e7940e45318'
MAX_PATH = 16


def mode3_caller_contract(report, path: list[int], sites: list[dict], *, command11=None) -> dict | None:
    """Source-linked mode3 entry transport, independent of table18 descriptors."""
    if not supported(report, 'table63-mode3') or path not in ([63], [11, 63], [0, 11, 63]):
        return None
    scope = '/'.join(f'{s["caller"]}+{s["offset"]:#x}' for s in sites) or '63'
    commands = {c.table: c.command for c in report.consumers}
    sources, shifts, parameters, assignments = [], [], [], []
    if len(path) > 1:
        if (command11 is None or command11 != commands.get(11) or
                recognize(11, bytes.fromhex(command11.raw)).status != 'supported' or
                sites[-1]['offset'] not in (0x6f, 0x87)):
            return None
        if path[0] == 0 and (not supported(report, 'root-transport') or sites[0]['offset'] != 0x89):
            return None
        for site in sites:
            source = commands.get(site['caller'])
            if source is None or site['rom_offset'] != source.rom_offset + site['offset']:
                return None
            callsite = instruction_source(source, site['offset'])
            if callsite.raw != bytes((82, site['callee'])).hex():
                return None
            sources.append(source)
            shifts.append((bytes.fromhex(source.raw)[5] & 127) // 4)
            if site['caller'] == 0:
                parameters.append(op('|', variable('root0.PS1'), 0x08000000))
                assignments.extend(instruction_source(source, offset) for offset in (0x81, 0x85))
            else:
                # Only byte3 is consumed by mode3. Low24 may be changed by earlier calls.
                parameters.append(op('|', low(variable(f'{scope}.table11.PS1')), 0x03000000))
                assignments.extend(instruction_source(source, offset) for offset in (0x57, 0x5b, site['offset'] - 4))
    return dict(path=path, callsites=sites, scope=scope, descriptor=None, modes=(3,),
        condition='table63 entry PS0.byte3 == 3; no descriptor selection',
        mode_condition=op('==', op('>>', variable(f'root{path[0]}.PS0'), 24), 3) if len(path) == 1 else constant(1),
        transport_sources=tuple(sources), parameter_shifts_dwords=tuple(shifts),
        entry_parameters=tuple(parameters), parameter_sources=tuple(assignments),
        mode3=mode3_effects(report, scope=scope), unsupported_reasons=[])


def caller_summaries(report, call_graph, roots, *, command11=None) -> tuple:
    """Summarize calls, never execution. Unknown transfers stay named inputs.

    Contracts assume sufficient PS storage, zero reg_block and returning callees.
    They establish conditional values at callsites, not call reachability.
    """
    selection_supported = supported(report, 'table18')
    result = []
    blocks = {d.id: d for d in report.descriptors if d.kind == 'init-register-block'}
    header = next((d.source for d in report.descriptors if d.id == 'vram-header'), None)
    verified11 = (command11 is not None and len(bytes.fromhex(command11.raw)) == command11.size
                  and sha256(bytes.fromhex(command11.raw)).hexdigest() == command11.sha256
                  and recognize(11, bytes.fromhex(command11.raw)).status == 'supported')
    transport0 = next((c.command for c in report.consumers if c.table == 0
                       and supported(report, 'root-transport')), None)

    def summarize(path, sites) -> None:
        parent = path[-2] if len(path) > 1 else None
        scope = '/'.join(f'{s["caller"]}+{s["offset"]:#x}' for s in sites) or str(path[0])
        base = dict(path=path, callsites=sites, scope=scope,
            assumptions=('sufficient PS storage', 'reg_block=0', 'all preceding calls return with defined behavior'),
            limits=dict(max_path=MAX_PATH, reachability='conditional; hardware polls and branches not solved'),
            unsupported_reasons=[], parameter_roles={})
        if parent in (30, 31, 63):
            source = next((c.command for c in report.consumers if c.table == parent), None)
            match = next((m for m in report.consumer_matches if m.table == parent), None)
            site = sites[-1]
            raw = bytes.fromhex(source.raw) if source else b''
            offset = site['offset']
            if (not source or not match or offset not in match.instruction_offsets or
                    raw[offset:offset + 2] != bytes((82, 18)) or site.get('rom_offset') != source.rom_offset + offset):
                result.append(dict(base, condition='table18 callsite has no audited instruction source',
                    unsupported_reasons=['caller source location or call operand differs']))
                return
        if parent == 31 and path == [30, 31, 18] and supported(report, 'table31-transport') and supported(report, 'table30-transport'):
            require(report, 'table31-transport')
            require(report, 'table30-transport')
            descriptor = blocks['memory-per-tile']
            read = variable(f'{scope}.t62+0x10.MMIO[0x5cd]')
            ordinal = low(op('>>', read, 16), 255)
            tuning = variable(f'{scope}.invalid-module.tuning-set-id')
            sources = []
            for module in reversed([d for d in report.descriptors if d.kind == 'vram-module']):
                source = _range(module.source, 0x16, 1)
                sources.append(source)
                tuning = choose(op('==', ordinal, module.fields['ordinal']), rom_word(source), tuning)
            iteration = variable(f'{scope}.iteration')
            selector = low(op('+', low(op('*', tuning, 6), 255), iteration), 255)
            request = op('<<', selector, 24)
            result.append(dict(base, condition='Tonga table30 passes low16 PS0=8; table31 mode8 iterates tile ordinal 0..5',
                descriptor=descriptor.id, data_block=descriptor.source.rom_offset, variant='tonga',
                block_pointer_source=_range(header, 8, 2), module_read_table=62, module_read_site=0x10,
                module_read_occurrence='latest preceding child', module_ordinal=ordinal,
                module_selector=selector, selected_module=low(selector, 127), module_byte_sources=tuple(sources),
                iteration_input=iteration.value, iteration_count=6, required_parent_low16=8,
                requested_clock=constant(0), selection_request=request, query=low(op('>>', selector, 7), 1),
                modes=(), dependencies=variables(request)))
            return
        if parent not in (30, 63):
            base.update(condition='inherited table18 data_block and PS0 are not statically resolved',
                        unsupported_reasons=['no audited descriptor-establishing caller on this path'])
            result.append(base)
            return
        is_clock = parent == 63
        clock_variant = capability(report, 'table63-mode01')
        mode2_site = is_clock and clock_variant and clock_variant.variant == 'tonga' and sites[-1]['offset'] == 0x54
        cap = capability(report, ('table63-mode2' if mode2_site else 'table63-mode01') if is_clock else 'table30-transport')
        if cap is None or cap.status != 'supported':
            result.append(dict(base, condition='consumer transport is unsupported',
                               unsupported_reasons=[cap.reason if cap else 'no contract']))
            return
        require(report, cap.name)
        variant = cap.variant
        descriptor = blocks['memory-clock-patch' if is_clock else 'memory-adjust']
        read_site = (0x2b if sites[-1]['offset'] == 0x30 else 0x4b) if is_clock and variant == 'tonga' else 0x1b if is_clock else 0x29
        module_table = parent
        if not is_clock and variant == 'tonga':
            module_table, read_site = 62, 0x10
        read = variable(f'{scope}.t{module_table}+{read_site:#x}.MMIO[0x5cd]')
        module_byte = low(op('>>', read, 16), 255)
        common = dict(base, descriptor=descriptor.id, data_block=descriptor.source.rom_offset,
            variant=variant, module_read_table=module_table, module_read_site=read_site,
            block_pointer_source=_range(header, 6 if is_clock else 4, 2),
            module_selector=module_byte, selected_module=low(module_byte, 127))
        if not is_clock:
            clock = constant(0xffffff)
            if variant == 'tonga':
                ordinal = module_byte
                module_byte = variable(f'{scope}.invalid-module.tuning-set-id')
                sources = []
                for module in reversed([d for d in report.descriptors if d.kind == 'vram-module']):
                    source = _range(module.source, 0x16, 1)
                    sources.append(source)
                    module_byte = choose(op('==', ordinal, module.fields['ordinal']), rom_word(source), module_byte)
                common.update(module_ordinal=ordinal, module_selector=module_byte,
                    selected_module=low(module_byte, 127), module_byte_sources=tuple(sources))
                clock = constant(0)
            request = op('|', clock, op('<<', module_byte, 24))
            common.update(condition='table30 overwrites PS0 with the audited clock and module selector',
                requested_clock=clock, selection_request=request,
                query=low(op('>>', module_byte, 7), 1), modes=(),
                parameter_roles={'PS0': 'overwritten; not an entry input'},
                dependencies=variables(request))
            result.append(common)
            return
        root = path[0]
        ps0, ps1 = variable(f'root{root}.PS0'), variable(f'root{root}.PS1')
        source11 = next((s for s in sites if s['caller'] == 11 and s['callee'] == 63), None)
        mode_choices = ((0, 1) if sites[-1]['offset'] == 0x30 else (2,)) if variant == 'tonga' else (0, 1, 2)
        unknowns = []
        if root != 63:
            if source11 and verified11 and (path[:2] == [11, 63] or path[:2] == [0, 11] and transport0):
                root_entry = op('|', variable('root0.PS1'), 0x08000000) if root == 0 else variable('root11.PS0')
                root_clock = low(root_entry)
                common['table11_entry_parameter0'] = root_entry
                common['transport_sources'] = (transport0, command11) if root == 0 else (command11,)
                common['ancestor_condition'] = 'table11 reaches the callsite; preceding polls and calls return; (entry byte3 & 4) == 0 for +0x98/+0xa4'
                if source11['offset'] in (0x98, 0xa4):
                    common['ancestor_condition_expression'] = op('==', low(op('>>', root_entry, 24), 4), 0)
                    common['ancestor_condition_sources'] = (_range(command11, 0x89, 4), _range(command11, 0x8d, 3))
                if source11['offset'] in (0x6f, 0x87):
                    return
                if source11['offset'] == 0x98:
                    mode_choices, ps0 = (1,), op('|', root_clock, 0x1000000)
                elif source11['offset'] == 0xa4:
                    mode_choices = (2,)
                    if supported(report, 'table48-return'):
                        returned = routine_return(report, scope=f'{scope}.t11+0x9a.table48')
                        ps0 = op('|', low(returned.expression), 0x2000000)
                        common['routine_return'] = returned
                        common['return_callsite_source'] = _range(command11, 0x9a, 2)
                        common['return_parameter_shift_dwords'] = (bytes.fromhex(command11.raw)[5] & 127) // 4
                    else:
                        ps0 = op('|', low(variable(f'{scope}.t11+0x9a.table48.return.PS0')), 0x2000000)
                        unknowns.append('table48 return variant is unsupported')
                    ps1 = root_clock
                else:
                    unknowns.append('unrecognized table11 callsite')
                common['caller_source'] = command11
            else:
                ps0, ps1 = variable(f'{scope}.table63.entry.PS0'), variable(f'{scope}.table63.entry.PS1')
                unknowns.append('intervening caller PS transfer is not audited; table63 entry parameters remain unknown')
        for mode in mode_choices:
            required = 'table63-mode2' if mode == 2 else 'table63-mode01'
            if not supported(report, required):
                result.append(dict(common, modes=(mode,), condition=f'table63 mode{mode} is unsupported',
                    unsupported_reasons=[capability(report, required).reason]))
                continue
            require(report, required)
            clock = low(ps1 if mode == 2 else ps0)
            query_flag = 0 if variant == 'tonga' and mode != 2 else 0x80000000
            request = op('|', op('|', clock, op('<<', module_byte, 24)), query_flag)
            item = dict(common, modes=(mode,), requested_clock=clock,
                conversion_clock=low(ps0) if mode == 2 else None,
                selection_request=request, query=low(op('>>', request, 31), 1),
                mode_condition=op('==', op('>>', ps0, 24), mode),
                condition=f'table63 mode{mode}; ' + ('table18 programs then caller restores register fields' if variant == 'tonga' and mode != 2 else 'query selects a record, then caller writes its payload'),
                parameter_roles={'PS0': 'mode in byte3; conversion clock in low24' if mode == 2 else 'mode in byte3; selection clock in low24',
                                 'PS1': 'selection clock in low24' if mode == 2 else 'overwritten from PS0'},
                unsupported_reasons=unknowns,
                other_modes='byte3 values 4..255 use the mode0/1 payload and PS0 selection clock' if root == 63 else None,
                dependencies=tuple(dict.fromkeys((*variables(request), *variables(ps0)))))
            result.append(item)

    def walk(path, sites) -> None:
        if path[-1] == 63:
            contract = mode3_caller_contract(report, path, sites, command11=command11)
            if contract is not None:
                result.append(contract)
        if path[-1] == 18:
            if selection_supported:
                summarize(path, sites)
            return
        if len(path) >= MAX_PATH:
            result.append(dict(path=path, callsites=sites,
                condition='caller propagation stopped at depth bound', unsupported_reasons=[f'max_path={MAX_PATH}']))
            return
        for edge in call_graph:
            if edge['caller'] == path[-1] and edge['present'] and edge['callee'] not in path:
                walk([*path, edge['callee']], [*sites, edge])
    for root in sorted(roots):
        walk([root], [])
    return tuple(result)


def render_callers(uses):
    lines = []
    for use in uses:
        lines.append('/* Conditional setting caller path ' + ' -> '.join(map(str, use['path']))
            + '; ' + use['condition'] + '; callsites ' + ', '.join(
                f't{s["caller"]}+{s["offset"]:#x}/ROM {s["rom_offset"]:#x}' for s in use['callsites']))
        for name in ('module_selector', 'requested_clock', 'conversion_clock', 'selection_request', 'query'):
            if use.get(name) is not None:
                lines.append(f' * {name}: {render(use[name])}')
        if use.get('mode3'):
            summary = use['mode3']
            lines.append(' * mode3 branch: ' + render(summary.condition))
            lines.append(' * parameter shifts: ' + str(use['parameter_shifts_dwords']))
        if use.get('routine_return'):
            lines.append(render_routine(use['routine_return']))
        if use.get('other_modes'):
            lines.append(' * ' + use['other_modes'])
        lines.append(' * parameter roles: ' + str(use.get('parameter_roles', {})))
        lines.append(' * limits: ' + str(use.get('limits', {})))
        for reason in use.get('unsupported_reasons', ()):
            lines.append(' * unresolved: ' + reason)
        lines.append(' */')
    return '\n'.join(lines)
