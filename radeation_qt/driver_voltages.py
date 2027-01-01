"""Voltages that the Linux radeon driver uses for the levels of a PowerPlay state on the HD 6000 to R9 280X.

The rules are those of btc_dpm.c, ni_dpm.c and si_dpm.c for normal use with one display. A fast display clock or video
encoding can need more.
"""
from collections.abc import Mapping, Sequence
from typing import NamedTuple

CLOCKS = {'VDDC': ('EngineClock', 'MemoryClock'), 'VDDCI': ('MemoryClock',)}  # With a dependency table for the rail
MAXIMUM_DIFFERENCE = 200  # Between VDDC and VDDCI, in mV


class Voltage(NamedTuple):
    value: int  # In mV, or the ID of a voltage that depends on the chip
    source: str = ''  # What asks for it, if it is not the voltage of the clock record
    video: bool = False  # Only for the state of video playback
    fixed: bool = True  # The same on all chips
    asked: frozenset[tuple[int, int]] = frozenset()  # The voltage in mV for each kind of chip, by its index


def driver_voltages(levels: Sequence[Mapping[str, int]], fastest: Mapping[str, int],
                    tables: Mapping[tuple[str, str], list[tuple[int, int]]], outputs: Mapping[str, list[int]],
                    ids: Mapping[int, int], hd7000: bool, video: bool) -> list[dict[str, Voltage]]:
    """Return the voltages of each level of a state, from low to high, by rail.

    The levels have an index, two clocks and two voltages, and fastest is the level that limits the dependency tables.
    These tables have a clock and a voltage in each row. The IDs have the voltages of one chip.
    """
    def mv(voltage: int) -> int:
        return ids.get(voltage, voltage)

    def order(voltage: int) -> tuple[int, bool]:  # A number counts as more than an ID with the same highest voltage.
        return mv(voltage), voltage < 0xff00

    def take(level: int, other: int, rail: str, reason: str) -> None:
        voltage = result[other][rail]
        result[level][rail] = Voltage(voltage.value, voltage.source or f"clock record {levels[other]['index']}, {reason}")

    def first(voltages: list[int], minimum: int) -> int:
        return next((voltage for voltage in voltages if voltage >= minimum), voltages[-1])

    result = [{rail: Voltage(level.get(rail, 0)) for rail in CLOCKS} for level in levels]
    clocks = [{clock: level[clock] for clock in CLOCKS['VDDC']} for level in levels]
    last = len(levels) - 1
    if hd7000:
        for i in reversed(range(last)):
            if mv(result[i + 1]['VDDC'].value) < mv(result[i]['VDDC'].value) < 0xff00:
                take(i, i + 1, 'VDDC', 'which is a higher level of the same state')
        for (_, clock), rows in tables.items():
            for level in clocks:
                level[clock] = min(level[clock], max((limit for limit, _ in rows), default=0) or level[clock])
    if hd7000 and video:
        for i in range(last):
            for rail in CLOCKS:
                if result[i][rail].value != result[last][rail].value:
                    take(i, last, rail, 'the highest level of the same state, for all its levels during video playback')
        clocks = [{clock: max(level[clock] for level in clocks[1:] or clocks) for clock in clocks[0]}] * len(levels)
    for i in range(1, len(levels)):
        for rail in ('VDDCI',) if hd7000 else CLOCKS:
            if order(result[i][rail].value) < order(result[i - 1][rail].value):
                take(i, i - 1, rail, 'which is a lower level of the same state')
        clocks[i] = {clock: max(value, clocks[i - 1][clock]) for clock, value in clocks[i].items()}
    for voltages, level in zip(result, clocks):
        for (rail, clock), rows in tables.items():
            if not rows:
                continue
            limit, source = fastest.get(rail, 0), f"clock record {fastest['index']}"
            wanted = next((voltage for maximum, voltage in rows if level[clock] <= maximum), None)
            if wanted is None:
                wanted = limit
                source += f', because the clocks of this record are above those in a {rail} dependency table'
            elif order(wanted) <= order(limit):
                limit, source = wanted, f'a {rail} dependency table at the clocks of this record'
            else:
                source += f', which limits the voltage that a {rail} dependency table asks for'
            own = voltages[rail].value
            # If the table asks for more, the driver takes the limit, even if it is lower than before.
            if mv(wanted) > mv(own) or limit == wanted and order(wanted) > order(own):
                voltages[rail] = Voltage(limit, source) if limit != own else voltages[rail]
        for low, high in (('VDDCI', 'VDDC'), ('VDDC', 'VDDCI')):
            highest = mv(voltages[high].value)
            if highest >= 0xff00:  # The driver accepts no voltage above the last one, so an unknown ID gives this at most.
                highest = max(outputs.get(high, [0xffff]))
            minimum = highest - MAXIMUM_DIFFERENCE
            if 0 < mv(voltages[low].value) < minimum < 0xff00 - MAXIMUM_DIFFERENCE and outputs.get(low):
                voltage = min(first(outputs[low], minimum), fastest[low], key=mv)
                if mv(voltage) != mv(voltages[low].value):
                    voltages[low] = Voltage(voltage, f'the {high} of this record, which can be at most {MAXIMUM_DIFFERENCE} mV higher')
                break
    return result
