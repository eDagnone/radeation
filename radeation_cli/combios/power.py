"""PowerPlay states, voltage switching, overdrive states and memory clock scripts in COMBIOS images.

Record layouts follow Linux v6.12 radeon_combios.c. docs/combios.md lists what the images add to it.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable

from ..binary import BiosError
from .scripts import DIRECTORY, Instruction, Script

# Operations of the memory clock table. Each gives the address of a script.
CLOCK_SCRIPTS = {3: 'pll', 4: 'mmio', 5: 'ram', 6: 'mc'}
THERMAL_CONTROLLERS = {1: 'LM63', 2: 'ADM1032'}
I2C_LINES = {1: 'MONID', 2: 'DVI_DDC', 3: 'VGA_DDC', 4: 'CRT2_DDC', 5: 'LCD_DDC', 6: 'GPIO'}
VOLTAGE_DELAYS = {1: 33, 2: 66, 3: 99, 4: 132}
# Output and output enable registers of the general purpose pins.
PINS = {'GPIOPAD': (0x19c, 0x1a0), 'MDGPIO': (0x1ac, 0x1b0)}


class _Reader:
    def __init__(self, data: bytes | bytearray) -> None:
        self.data = data
        pcir = int.from_bytes(data[0x18:0x1a], 'little')
        self.size = min(len(data), int.from_bytes(data[pcir + 16:pcir + 18], 'little') * 512)
        self.header = self.word(0x48)

    def span(self, offset: int, size: int) -> bytes | bytearray:
        if offset < 0 or offset + size > self.size:
            raise BiosError(f'COMBIOS power data {offset:#x}+{size:#x} exceeds the PCI image')
        return self.data[offset:offset + size]

    def byte(self, offset: int) -> int:
        return self.span(offset, 1)[0]

    def word(self, offset: int) -> int:
        return int.from_bytes(self.span(offset, 2), 'little')

    def dword(self, offset: int) -> int:
        return int.from_bytes(self.span(offset, 4), 'little')

    def pointer(self, name: str) -> int:
        relative = DIRECTORY[name]
        return self.word(self.header + relative) if relative + 2 <= self.byte(self.header + 6) else 0

    def mobile_pointer(self, relative: int) -> int:
        table = self.pointer('mobile')
        return self.word(table + relative) if table and relative + 2 <= self.byte(table + 1) else 0


def _register_script(rom: _Reader, offset: int, kind: str, name: str) -> Script:
    """Decode records of a register index, an AND mask and an OR value. MMIO indices are 16-bit dword indices."""
    width = 2 if kind == 'mmio' else 1
    position = offset
    instructions = []
    try:
        while rom.span(position, width) != b'\xff' * width:
            index = int.from_bytes(rom.span(position, width), 'little')
            mask = rom.dword(position + width)
            instructions.append(Instruction(
                position, width + 8, index, 'mask' if mask else 'write', kind, index * (4 if kind == 'mmio' else 1),
                rom.dword(position + width + 4), mask or None, position + width + 4, 4))
            position += width + 8
    except BiosError as error:
        return Script(name, kind, offset, position, tuple(instructions), False, str(error))
    instructions.append(Instruction(position, width, (1 << 8 * width) - 1, 'end'))
    return Script(name, kind, offset, position + width, tuple(instructions), True)


def clock_ranges(data: bytes | bytearray) -> tuple[list[dict], list[Script]]:
    """Return the memory clock ranges and the scripts that set up the memory controller for each."""
    from .scripts import decode_script
    rom = _Reader(data)
    position = rom.pointer('mem_clk')
    ranges, scripts = [], {}
    while position and (operation := rom.byte(position)) != 0xff:
        if operation == 1:
            ranges.append(dict(offset=position, minimum=rom.word(position + 1), maximum=rom.word(position + 3),
                               scripts=[]))
            position += 5
            continue
        if operation not in CLOCK_SCRIPTS or not ranges:
            raise BiosError(f'Unknown memory clock table operation {operation:#x} at {position:#x}')
        offset, kind = rom.word(position + 1), CLOCK_SCRIPTS[operation]
        position += 3
        if offset < 0x50:  # Some ranges leave out a script.
            continue
        if offset not in scripts:
            name = f'mem_clk_{kind}_{offset:04x}'
            scripts[offset] = (decode_script(data, offset, kind, end=rom.size, name=name) if kind == 'ram' else
                               _register_script(rom, offset, kind, name))
        ranges[-1]['scripts'].append(scripts[offset].name)
    return ranges, list(scripts.values())


def _power_states(rom: _Reader) -> list[dict]:
    table = rom.mobile_pointer(0x11)
    if not table:
        return []
    revision, size, count = rom.span(table, 3)
    stride = 17 if revision > 6 else 16
    if not 2 <= revision <= 7 or size != 5 + stride * count:
        raise BiosError(f'Unsupported PowerPlay revision {revision} with {count} states in {size} bytes')
    states = []
    for at in range(table + 5, table + size, stride):
        flags = rom.word(at)
        pin_table, pins = (at + 11, 1) if revision < 6 else (rom.word(at + 12), rom.byte(at + 11))
        pins = [dict(register=rom.word(pin_table + i * 3) * 4, bit=rom.byte(pin_table + i * 3 + 2))
                for i in range(pins if pin_table else 0) if rom.word(pin_table + i * 3)]
        delay = VOLTAGE_DELAYS.get(rom.word(at + 14) >> 8 & 7, 0) if revision > 4 else 0
        states.append(dict(
            offset=at, size=stride, flags=flags, mclk=rom.dword(at + 2), sclk=rom.dword(at + 6),
            low_voltage=bool(flags & 4), low_voltage_level=flags >> 3 & 1, voltage_pins=pins,
            voltage_delay_us=delay, pcie_lanes=rom.byte(at + 16) if revision > 6 else None))
    return states


def _overdrive(rom: _Reader) -> tuple[dict | None, list[dict]]:
    table = rom.pointer('overdrive')
    if not table:
        return None, []
    revision, size = rom.span(table, 2)
    if revision > 2 or size < 9:
        raise BiosError(f'Unsupported overdrive table revision {revision}')
    controller, line, address = rom.span(table + (4 if revision else 3), 3)
    thermal = dict(offset=table, controller=THERMAL_CONTROLLERS.get(controller, f'type {controller}'),
                   i2c_line=I2C_LINES.get(line & 0x3f, f'line {line & 0x3f}'),
                   i2c_address=address >> 1) if controller else None
    states = []
    if revision == 0:
        for at in range(table + 9, table + size - 5, 6):
            low, high = rom.span(at, 2)
            record = rom.word(at + 4)
            if not record:
                break
            if low > high or record < 0x50:
                raise BiosError(f'Invalid overdrive state at {at:#x}')
            states.append(dict(offset=at, record=record, minimum_temperature=low, maximum_temperature=high,
                               mclk=rom.dword(record + 2), sclk=rom.dword(record + 6)))
    return thermal, states


def _gpio_defaults(rom: _Reader) -> list[dict]:
    table = rom.mobile_pointer(0x13)
    if not table:
        return []
    revision, size, count = rom.span(table, 3)
    if revision != 1 or size != 3 + count * 10:
        raise BiosError(f'Unsupported GPIO table revision {revision}')
    return [dict(offset=at, register=rom.word(at), and_mask=rom.dword(at + 2), or_value=rom.dword(at + 6))
            for at in range(table + 3, table + size, 10)]


def discover(data: bytes | bytearray) -> dict:
    """Read each table. A table with an unknown layout only adds a diagnostic."""
    rom = _Reader(data)
    power = dict(states=[], overdrive=[], thermal=None, gpio_defaults=[], clock_ranges=[], diagnostics=[])

    def attempt(read: Callable) -> object:
        try:
            return read()
        except BiosError as error:
            power['diagnostics'].append(str(error))
            return None

    power['states'] = attempt(lambda: _power_states(rom)) or []
    power['thermal'], power['overdrive'] = attempt(lambda: _overdrive(rom)) or (None, [])
    power['gpio_defaults'] = attempt(lambda: _gpio_defaults(rom)) or []
    power['clock_ranges'] = (attempt(lambda: clock_ranges(data)) or ([], []))[0]
    return power


def fan_registers(data: bytes | bytearray) -> tuple[int, int, dict[int, tuple[int, int, bool]]] | None:
    """Return the table and the last value written to each LM63 register, with its ROM offset."""
    try:
        rom = _Reader(data)
        table = rom.pointer('fan')
        if not table:
            return None
        revision, size, address = rom.span(table, 3)
        if revision or address != 0x98 or size < 6 or (size - 6) % 3 or rom.word(table + size - 2) != 0xffff:
            return None
        registers = {}
        for at in range(table + 4, table + size - 2, 3):
            register, operation, value = rom.span(at, 3)
            if operation != 0xc0:
                return None
            registers[register] = (at + 2, value, False)
    except BiosError:
        return None
    return table, size, registers


def gpio_outputs(scripts: Iterable[Script], states: Iterable[dict]) -> list[dict]:
    """Return the pins that each script leaves driven, and the voltage pins that it sets and then releases."""
    voltage = {(pin['register'], pin['bit']) for state in states for pin in state['voltage_pins']}
    result = []
    for script in scripts:
        registers = {}
        for i in script.instructions:
            if i.space == 'mmio' and i.operation in ('write', 'mask'):
                known, value = registers.get(i.address, (0, 0))
                kept = i.and_mask or 0
                registers[i.address] = known & kept | ~kept & 0xffffffff | i.value, value & kept | i.value
        for port, (output, enable) in PINS.items():
            (known, levels), (known_enable, enabled) = (registers.get(register, (0, 0)) for register in (output, enable))
            for bit in range(32):
                driven = bool(enabled >> bit & 1)
                if (known & known_enable) >> bit & 1 and (driven or (output, bit) in voltage):
                    result.append(dict(script=script.name, port=port, register=output, bit=bit,
                                       level=levels >> bit & 1, driven=driven))
    return result


def _pin(pin: dict) -> str:
    port = next((port for port, registers in PINS.items() if pin['register'] in registers), f'{pin["register"]:#x}')
    return f'{port} bit {pin["bit"]}'


def add_fields(data: bytes | bytearray, add: Callable[..., dict], tables: Iterable[dict]) -> None:
    """Add the clocks, temperatures and voltage flags of PowerPlay and overdrive states."""
    power = discover(data)
    used = [(table['offset'], table['size']) for table in tables]

    def free(offset: int, size: int) -> bool:
        return not any(max(offset, start) < min(offset + size, start + width) for start, width in used)

    for index, state in enumerate(power['states']):
        at = state['offset']
        if not free(at, state['size']):
            continue
        group, path = f'PowerPlay state {index}', f'powerplay.{index}.'
        add(path + 'misc', group, 'Miscellaneous flags', at, 2, editable=False,
            reason='The flags select how the state is used. The voltage flag has its own field.')
        for name, relative in (('sclk', 6), ('mclk', 2)):
            add(path + name, group, name.upper(), at + relative, 4, unit='10 kHz', description='State clock.')
        pins = state['voltage_pins']
        reason = None if pins else 'This state names no voltage pin.'
        field = add(path + 'low_voltage', group, 'Low voltage', at, 1, low=2, bits=1,
                    editable=bool(pins), reason=reason,
                    description=f'The driver sets {_pin(pins[0])} to {state["low_voltage_level"]} in this state. '
                                'The BIOS does not store the voltages.' if pins else None)
        field['choices'] = [dict(value=0, label='Disabled'), dict(value=1, label='Enabled')]
        if state['pcie_lanes'] is not None:
            known = state['pcie_lanes'] in (1, 2, 4, 8, 16)
            lanes = add(path + 'pcie_lanes', group, 'PCIe lanes', at + 16, 1, editable=known,
                        reason=None if known else 'Unknown PCIe lane count')
            lanes['allowed_values'] = [1, 2, 4, 8, 16]
    for index, state in enumerate(power['overdrive']):
        at, record = state['offset'], state['record']
        if not free(at, 6) or not free(record, 10):
            continue
        used.append((record, 10))
        group, path = f'Overdrive power state {index}', f'overdrive.{index}.'
        for name, relative in (('minimum_temperature', 0), ('maximum_temperature', 1)):
            add(path + name, group, name.replace('_', ' ').capitalize(), at + relative, 1, unit='°C',
                description='The temperature range of this state.')['maximum'] = 127
        for name, relative in (('sclk', 6), ('mclk', 2)):
            add(path + name, group, name.upper(), record + relative, 4, unit='10 kHz',
                description='Clock in this temperature range.')


def format_power(power: dict) -> list[str]:
    lines = ['\nPower:']
    states = power['states']
    switched = [state for state in states if state['low_voltage'] and state['voltage_pins']]
    outputs = power['gpio_outputs']
    if switched:
        state = switched[0]
        pin, level = state['voltage_pins'][0], state['low_voltage_level']
        lines.append(f'  Voltage: {_pin(pin)} selects it, and {level} is the lower level. The BIOS does not store the voltages.')
        lines.extend(f'  Voltage: this state also names {_pin(other)}, with no known meaning.'
                     for other in state['voltage_pins'][1:])
        lines.extend(f'  Voltage: {item["script"]} selects the {"lower" if item["level"] == level else "higher"} level'
                     + ('' if item['driven'] else ' and then releases the pin')
                     for item in outputs if (item['register'], item['bit']) == (pin['register'], pin['bit']))
    else:
        lines.append('  Voltage: this BIOS does not describe a switchable regulator.')
    for index, state in enumerate(states):
        lines.append(f'  PowerPlay state {index}: core {state["sclk"] / 100:g} MHz, memory {state["mclk"] / 100:g} MHz'
                     + (f', {"low" if state["low_voltage"] else "full"} voltage' if state['voltage_pins'] else '')
                     + (f', {state["voltage_delay_us"]} us voltage delay' if state['voltage_delay_us'] else '')
                     + (f', {state["pcie_lanes"]} PCIe lanes' if state['pcie_lanes'] is not None else ''))
    for index, state in enumerate(power['overdrive']):
        lines.append(f'  Overdrive state {index}: {state["minimum_temperature"]} to {state["maximum_temperature"]} C, '
                     f'core {state["sclk"] / 100:g} MHz, memory {state["mclk"] / 100:g} MHz')
    if thermal := power['thermal']:
        lines.append(f'  Thermal controller: {thermal["controller"]} at I2C address {thermal["i2c_address"]:#x}'
                     f' on {thermal["i2c_line"]}')
    for item in power['clock_ranges']:
        lines.append(f'  Memory clock {item["minimum"] / 100:g} to {item["maximum"] / 100:g} MHz: '
                     + ', '.join(item['scripts']))
    driven = {}
    for item in outputs:
        if item['driven']:
            driven.setdefault((item['script'], item['port'], item['level']), []).append(str(item['bit']))
    lines.extend(f'  {script} drives {port} {"high" if level else "low"}: bit {", ".join(bits)}'
                 for (script, port, level), bits in driven.items())
    lines.extend('  ' + diagnostic for diagnostic in power['diagnostics'])
    return lines
