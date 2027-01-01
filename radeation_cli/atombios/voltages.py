"""Core and memory voltages that ASIC_Init of X1800 and X1900 cards sets through SetVoltage.

A voltage table has a header with the base voltage in 50 mV, the number of steps, the bytes per step, the step in mV and
the I2C address and register. One converter code for each step follows. SetVoltage takes the table and the step.
X1600 cards only have a pin that could select the core voltage.
"""
from collections.abc import Callable
import re

from .timings import _r5xx_vendor
from ..binary import BiosError, Image

CORE_TABLE, MVDDC_TABLE, MVDDQ_TABLE = 25, 26, 29
_HEADER = 15
_CLASSES = (10, 11)  # R520 and R580. Other cards have the same tables without the converters.
# PS[2] = 0x00XX0601, where 1 is VDDC and XX is the step, then a call to SetVoltage.
_BOOT_CORE = re.compile(rb'\x02\x05\x02\x01\x06(.)\x00\x52\x43', re.DOTALL)
# SetVoltage for MVDDC with the low byte that AdjustMemoryController returned, then for MVDDQ with the high byte.
_BOOT_MEMORY = bytes.fromhex('020d020202 02a20200 5243 020d020302 02aa0200 5243')
_IF_VENDOR = re.compile(rb'\x3e\x25\x00(.)\x44(..)', re.DOTALL)
_RETURN_STEPS = re.compile(rb'\x02\x0d\x00(..)', re.DOTALL)
# ASIC_Init of X1600 cards makes GPIO 15 an output (registers 0x66 and 0x68) and sets its level in bit 15 of 0x67.
_BOOT_PIN = re.compile(rb'\x0d\x0d\x67\x00\x00([\x03\x83])\x0d\x0d\x66\x00\x00\x83\x0d\x0d\x68\x00\x00\x80'
                       rb'|\x0d\x65\x66\x00\x83\x0d\x65\x68\x00\x83\x0d\x65\x67\x00([\x00\x80])')


def voltage_steps(image: Image, index: int) -> list[tuple[int, int | None]]:
    """Return the converter code and the voltage in mV of each step. The voltage is None if the header does not fit."""
    table = next((item for item in image.tables if (item['kind'], item['index']) == ('data', index)), None)
    if table is None or (table['format'], table['revision']) != (1, 1) or table['size'] <= _HEADER:
        return []
    raw = image.span(table['offset'], table['size'])
    base, count, width, step = int.from_bytes(raw[4:6], 'little') * 50, *raw[8:11]
    if not width:
        return []
    codes = raw[_HEADER::width]
    return [(code, base + number * step if len(codes) == count else None) for number, code in enumerate(codes)]


def lowest_core_step(image: Image, device_class: int | None) -> int:
    """Return the first step from which every code fits the five output pins of an LM64 (register 0x1B)."""
    if device_class not in (*_CLASSES, None):  # A card with an unknown ID can have the LM64.
        return 0
    return max((number + 1 for number, (code, _) in enumerate(voltage_steps(image, CORE_TABLE)) if code > 31), default=0)


def _limit(field: dict, steps: list[tuple[int, int | None]], lowest: int = 0) -> None:
    field['choices'] = [dict(value=number, label=f'Step {number} (code {code:#04x})' if voltage is None else f'{voltage} mV')
                        for number, (code, voltage) in enumerate(steps) if number >= lowest]
    field['allowed_values'] = [choice['value'] for choice in field['choices']]


def _add_pin(image: Image, add: Callable[..., dict]) -> None:
    """Add the level that ASIC_Init of X1600 cards gives GPIO 15."""
    try:
        start = image.table('command', 0)
    except BiosError:
        return
    found = list(_BOOT_PIN.finditer(image.span(start['offset'], start['size'])))
    if len(found) != 1:
        return
    field = add('boot.voltage_pin', 'Boot voltage', 'Possible core voltage pin (GPIO 15)',
                start['offset'] + found[0].start(found[0].lastindex), 1,
                description='Level of GPIO 15 when the card starts. Mobility Radeon BIOSes select the lower core voltage '
                            'with a high level on this pin. It is not confirmed that X1600 cards do too, so a low level '
                            'may raise the voltage or do nothing. Measure it on the card.')
    field['choices'] = [dict(value=field['value'] | 0x80, label='High'), dict(value=field['value'] & 0x7f, label='Low')]
    field['allowed_values'] = [choice['value'] for choice in field['choices']]


def add_fields(image: Image, device_class: int | None, add: Callable[..., dict]) -> None:
    if device_class == 12:
        _add_pin(image, add)
    if device_class not in _CLASSES:
        return
    try:
        start = image.table('command', 0)
        adjust = image.table('command', 18)
    except BiosError:
        return
    raw = image.span(start['offset'], start['size'])
    boot = list(_BOOT_CORE.finditer(raw))
    steps = voltage_steps(image, CORE_TABLE)
    if len(boot) == 1 and steps:
        field = add('boot.voltage_index', 'Boot voltage', 'Core voltage (VDDC)', start['offset'] + boot[0].start(1), 1,
                    description='Core voltage that the BIOS sets when the card starts. '
                                'PowerPlay states with their own voltage replace it.')
        _limit(field, steps, lowest_core_step(image, device_class))
    if raw.count(_BOOT_MEMORY) != 1:
        return
    raw = image.span(adjust['offset'], adjust['size'])
    vendors = {int.from_bytes(match[2], 'little'): match[1][0] for match in _IF_VENDOR.finditer(raw)}
    starts = sorted(vendors)
    for position, end in zip(starts, [*starts[1:], len(raw)]):
        match = _RETURN_STEPS.search(raw, position, end)
        if not match:
            continue
        vendor = vendors[position]
        name = _r5xx_vendor({vendor}, set(vendors.values()), device_class)
        for byte, (rail, index) in enumerate((('mvddc', MVDDC_TABLE), ('mvddq', MVDDQ_TABLE))):
            steps = voltage_steps(image, index)
            if not steps:
                continue
            description = 'Memory voltage that the BIOS sets when the card starts, if the memory is from this vendor.'
            if steps[0][1] is None:
                description += (' The BIOS does not give the voltage of these steps. '
                                'On X1900 cards a higher converter code gives a higher voltage.')
            field = add(f'memory.voltage.{vendor:02x}.{rail}', f'Memory voltage, {name}',
                        'Memory core voltage (MVDDC)' if rail == 'mvddc' else 'Memory I/O voltage (MVDDQ)',
                        adjust['offset'] + match.start(1) + byte, 1,
                        description=description)
            _limit(field, steps)
