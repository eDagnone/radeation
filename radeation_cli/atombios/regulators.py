"""Voltage levels that SetVoltage stores in the regulator chips of HD 4800 to R9 200 cards.

VoltageObjectInfo lists the chip registers to write at startup, and the voltage that the driver expects for each
combination of two GPIO pins. The pins select one of four levels in the chip, in the order of their registers.
"""
from collections.abc import Iterator
from typing import NamedTuple

from ..binary import Image


class Level(NamedTuple):
    rail: str
    number: int
    offset: int  # In the image, one byte
    voltages: dict[int, float]  # mV for each code from 800 to 1400 mV, and for the stored code
    names: list[int]  # Voltages in mV that the driver expects from this level
    leakage: int | None  # The level is for chips with this leakage ID. 255 means all others.


class _Chip(NamedTuple):
    registers: tuple[int, ...]
    base: float
    step: float
    fraction: bool = False  # The next register holds a fraction of a step


# By regulator ID and I2C address. The formulas match the voltages in the GPIO tables of the same BIOSes.
_VT1165 = _Chip((0x15, 0x16, 0x17, 0x18), 450, 12.5)
_UP1637 = _Chip((0xd4, 0xd5, 0xd6, 0xd7), 600, 5)
_CHIPS = {
    (3, 0xe0): _VT1165, (3, 0xe2): _VT1165,
    (3, 0x80): _Chip((0xd4, 0xd5, 0xd6, 0xd7), 1350, -12.5),
    (3, 0xa2): _UP1637, (5, 0xa6): _UP1637, (10, 0x8e): _UP1637,
    (7, 0xe0): _Chip((0x94, 0x96, 0x98, 0x9a), 250, 10, fraction=True),
    (8, 0x60): _Chip((0xc6, 0xc7, 0xc8, 0xc9), 306.25, 6.25),
}
_RAILS = {1: 'VDDC', 4: 'VDDCI'}
PREFIX = 'voltage/levels/'  # Of the field paths in GCN exports


def _objects(raw: bytes, revision: tuple[int, int]) -> Iterator[tuple[int, int, int, int]]:
    """Yield the type, mode, start and end of each object."""
    at, modern = 4, revision == (3, 1)
    while at + 4 <= len(raw):
        size = int.from_bytes(raw[at + 2:at + 4], 'little') if modern else raw[at + 1]
        if size < 4 or at + size > len(raw):
            return
        yield raw[at], raw[at + 1] if modern else 0, at, at + size
        at += size


def _names(raw: bytes, revision: tuple[int, int], at: int, end: int) -> dict[int, list[int]]:
    """Read the voltages in mV of a GPIO object by level."""
    def word(offset: int, size: int = 2) -> int:
        return int.from_bytes(raw[offset:offset + size], 'little')

    if revision == (3, 1):
        mask = word(at + 8, 4)
        pins = [bit for bit in range(32) if mask >> bit & 1]
        rows = [(sum((word(row, 4) >> bit & 1) << i for i, bit in enumerate(pins)), word(row + 4))
                for row in range(at + 12, end - 5, 6)]
    elif revision == (1, 2):
        rows = [(word(row), word(row + 2)) for row in range(at + 22, end - 3, 4)]
    else:
        rows = [(code, word(at + 18) + i * word(at + 20)) for i, code in enumerate(raw[at + 26:end])]
    names = {}
    for code, voltage in rows:
        names.setdefault(code, []).append(voltage)
    return names


def _blocks(raw: bytes, revision: tuple[int, int], at: int, end: int) -> Iterator[tuple[tuple[int, int], dict]]:
    """Yield each chip of an I2C object and the places of its register values. Old objects can hold two chips."""
    width = 1 if revision == (1, 1) else 2
    at, skip = (at + 4, 8) if revision == (3, 1) else (at + 2, 24 if width == 1 else 20)
    while at + skip <= end:
        chip, registers, row = (raw[at], raw[at + 2]), {}, at + skip
        while row + 2 * width <= end and raw[row] != 0xff:
            registers.setdefault(raw[row], []).append(row + width)
            row += 2 * width
        yield chip, registers
        if revision == (3, 1) or raw[at + skip - 4] in (0, 0xff):
            return
        at += raw[at + skip - 4]


def levels(image: Image) -> list[Level]:
    table = next((item for item in image.tables if (item['kind'], item['index']) == ('data', 32)), None)
    revision = table and (table['format'], table['revision'])
    if revision not in ((1, 1), (1, 2), (3, 1)):
        return []
    raw = image.span(table['offset'], table['size'])
    names, chips = {}, []
    for kind, mode, at, end in _objects(raw, revision):
        gpio = mode == 0 if revision == (3, 1) else raw[at + 2] == 0x80
        if kind in _RAILS and gpio:
            names[_RAILS[kind]] = _names(raw, revision, at, end)
        elif (kind in _RAILS and mode == 3) if revision == (3, 1) else kind == 5:
            for i, block in enumerate(_blocks(raw, revision, at, end)):
                # The HD 4890 does not say what its second chip supplies.
                rail = _RAILS[kind] if revision == (3, 1) else 'VDDC' if not i else 'VDDCI' if 'VDDCI' in names else 'Regulator 2'
                chips.append((rail, *block))
    result = []
    for rail, key, registers in chips:
        chip = _CHIPS.get(key)
        if chip is None or not all(register in registers for register in chip.registers):
            continue
        for number, register in enumerate(chip.registers):
            for at in registers[register]:
                value, high = raw[at], raw[at + 1] if revision != (1, 1) else 0
                if revision == (3, 1) and high:
                    continue  # SetVoltage replaces it with a voltage of the leakage object
                part = raw[registers[register + 1][0]] / 256 if chip.fraction and register + 1 in registers else 0
                voltages = {code: chip.base + chip.step * (code + part) for code in range(256)}
                result.append(Level(rail, number, table['offset'] + at,
                                    {code: mv for code, mv in voltages.items() if 800 <= mv <= 1400 or code == value},
                                    names.get(rail, {}).get(number, []), high or None))
    return result


def describe(level: Level) -> dict:
    """Return the name, the description and the choices of a field for this level."""
    name = f'{level.rail} level {level.number}'
    if level.leakage is not None:
        name += ' (other chips)' if level.leakage == 255 else f' (leakage ID {level.leakage})'
    text = 'Voltage that the regulator chip gives when the GPIO pins select this level.'
    if level.rail == 'Regulator 2':
        text += ' The BIOS does not say what this regulator supplies.'
    else:
        text += ' The driver and the PowerPlay states still show the old voltage after a change.'
    choices = [dict(label=f'{voltage:g} mV', value=code)
               for code, voltage in sorted(level.voltages.items(), key=lambda item: item[1])]
    return dict(name=name, description=text, choices=choices, allowed_values=[choice['value'] for choice in choices])


def append_gcn(image: Image, fields) -> None:
    seen = set()
    for level in levels(image):
        path = f'{PREFIX}{level.rail.lower()}_{level.number}'
        if path in seen:
            continue
        seen.add(path)
        text = describe(level)
        field = fields.add(path, 'Voltage', text['name'],
                           level.offset, 1, description=text['description'])
        field.update(choices=text['choices'], allowed_values=text['allowed_values'])


def append_legacy(image: Image, fields: list[dict]) -> None:
    for index, level in enumerate(levels(image)):
        start = image.table('data', 32)['offset']
        fields.append(dict(describe(level), path=[1, 92, index], tab='Voltage', function='Regulator levels',
                           offset=level.offset, kind='u8', radix=10, ext_flags=0, supported=True, read_only=False,
                           unsupported_reason='', bits=8, anchor=['data', 32, level.offset - start]))
