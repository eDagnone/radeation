"""The voltage rules of btc_dpm.c, ni_dpm.c and si_dpm.c in Linux for one display, to check the editor against.

This reads a built BIOS and shares no calculation with the editor.
"""
from radeation_cli.atombios.regulators import labels
from radeation_cli.binary import Image
from radeation_cli.engine import export_document


def _dependency(rows: list[tuple[int, int]], clock: int, limit: int, voltage: int) -> int:
    if not rows:
        return voltage
    wanted = next((value for maximum, value in rows if clock <= maximum), None)
    if wanted is None:
        return max(voltage, limit)
    return min(wanted, limit) if voltage < wanted else voltage


def _closest(table: list[int], voltage: int) -> int:
    return next((value for value in table if value >= voltage), table[-1])


def clock_record_voltages(rom: bytes, ids: dict[int, int] = {}, video: bool = True) -> dict[int, set[tuple[int, int]]]:
    """Return the VDDC and VDDCI in mV of each clock record, one pair for each state that uses it.

    The IDs give these voltages, or else those of the BIOS. An unknown one stays an ID. Without video, those of
    playback are only for records that no normal state uses.
    """
    powerplay = export_document(rom)['powerplay']
    sections = {name: [{key: entry['value'] for key, entry in record['fields'].items()} for record in shape['records']]
                for name, shape in powerplay['sections'].items()}
    tables = labels(Image(rom, strict=False))
    ids = {row.leakage_id: row.voltage for row in tables.get('VDDC', []) if row.leakage_id} | ids
    hd7000 = powerplay['table']['format_revision'] == 6

    def rows(name: str) -> list[tuple[int, int]]:
        # si_dpm.c replaces the IDs before it reads these tables, which has no effect.
        return [(row['Clock'], row['Voltage'] if hd7000 else ids.get(row['Voltage'], row['Voltage'])) for row in sections.get(name, [])]

    core, memory, memory_vddci = (rows(name) for name in ('vddc_sclk_dependency', 'vddc_mclk_dependency', 'vddci_mclk_dependency'))
    records = [[record['EngineClock'], record['MemoryClock'], ids.get(record['VDDC'], record['VDDC']), record.get('VDDCI', 0)]
               for record in sections['clocks']]
    states, alone, limit = [], [], None
    for state in sections['states']:
        kind = sections['nonclock'][state['NonClockInfoIndex']]
        items = [value for key, value in state.items() if key.startswith('ClockInfoIndex')]
        if kind['Classification'] & 8:
            continue  # The startup voltage
        if kind.get('Classification2', 0) & 2:  # The ultra low voltage state, which has no rules
            alone += items
            continue
        states.append((items, kind.get('DCLK', 0)))
        if kind['Classification'] & 7 == 5:
            limit = records[items[-1]]
    found, normal = {}, {index for items, playback in states if not playback for index in items}
    for items, playback in states:
        levels = [list(records[index]) for index in items]
        if core or memory:
            if hd7000:
                for level, above in zip(levels[-2::-1], levels[:0:-1]):
                    level[2] = min(level[2], above[2])
                for level in levels:
                    level[0] = min(level[0], max(clock for clock, _ in core))
                    level[1] = min(level[1], *(max(clock for clock, _ in table) for table in (memory, memory_vddci) if table))
                if playback:
                    levels[0] = levels[-1]
                    levels = [[max(level[0] for level in levels), max(level[1] for level in levels), *levels[-1][2:]]] * len(levels)
                    levels = [list(level) for level in levels]
            for below, level in zip(levels, levels[1:]):
                level[:] = map(max, below, level)
            for level in levels:
                level[2] = _dependency(memory, level[1], limit[2], _dependency(core, level[0], limit[2], level[2]))
                level[3] = _dependency(memory_vddci, level[1], limit[3], level[3])
                if 0 < level[3] < level[2] - 200 and level[2] < 0xff00 and 'VDDCI' in tables:
                    level[3] = min(_closest([row.voltage for row in tables['VDDCI']], level[2] - 200), limit[3])
                elif 0 < level[2] < level[3] - 200:
                    level[2] = min(_closest([row.voltage for row in tables['VDDC']], level[3] - 200), limit[2])
        for index, level in zip(items, levels):
            if video or not playback or index not in normal:
                found.setdefault(index, set()).add(tuple(level[2:]))
    for index in alone:
        if index not in found:
            found[index] = {tuple(records[index][2:])}
    return found
