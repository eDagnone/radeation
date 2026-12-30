"""Clocks, memory timings and display settings of Rage 128 BIOSes.

Register fields come from ATI's RAGE 128 VR/GL Register Reference Manual.
"""
import re

from ..combios import controls as combios_controls
from .. import crt_modes
from ..binary import BiosError
from ..memory_timing_names import timing_name

HEADER = b'\x02\xa0'
# Power-on: set the memory PLL, the engine PLL and four pixel clocks.
CLOCKS = re.compile(rb'\xbb(?P<mclk>..)\xe8(?P<set_mclk>..)\xbb(?P<sclk>..)\xe8(?P<set_sclk>..)\xbb..\xb9\x04\0\x53\x51\x2e\x8b\x1f', re.DOTALL)
SET_PLL = bytes.fromhex('5351d1ebfec1')  # Near the start of both routines that set a PLL.
RAMDAC_LIMIT = 25000  # 10 kHz. Linux aty128fb uses the same limit.

CYCLES = 'Register encoding. Memory clock cycles = value + 1.'
PLAIN = 'Memory clock cycles.'
REFRESH_LIMITS = (50, 66, 75, 83, 90, 95, 100, 105, 110, 115, 120, 125)
REFRESH = tuple(f'{low}-{high} MHz' for low, high in zip((10, *REFRESH_LIMITS), REFRESH_LIMITS)) + ('125 MHz and above',)
# Path, register, low bit, bits, smallest and largest documented value, description.
TIMINGS = (
    ('tcl', 0x158, 20, 3, 2, 3, 'CAS latency in memory clock cycles. Edits also change the mode register of the memory '
     'and the read data latch delay if they match.'),
    ('trp', 0x144, 0, 2, 0, 3, CYCLES), ('trcd', 0x144, 2, 2, 0, 3, CYCLES), ('tras', 0x144, 4, 3, 0, 7, CYCLES),
    ('trrd', 0x144, 8, 2, 1, 3, PLAIN), ('tr2w', 0x144, 10, 2, 1, 2, PLAIN), ('twr', 0x144, 12, 2, 0, 3, PLAIN),
    ('tr2r', 0x144, 16, 2, 0, 3, PLAIN + ' Applies between two memory chips on the same data lines.'),
    ('trefi', 0x140, 28, 4, 0, 12, 'Refresh rate, selected by the memory clock.'),
)
NAMES = {'tr2r': 'tR2R', 'trefi': 'tREFI', 'trrd': 'tRRD', 'tr2w': 'tR2W', 'twr': 'tWR'}


def image_size(data) -> int | None:
    """Return the size of a Rage 128 image, or None for other BIOSes.

    Its PCI directory can give a size above that of the image itself, which the checksum covers.
    """
    if len(data) < 0x50 or data[0x30:0x3a] != b' 761295520':
        return None
    header, size = int.from_bytes(data[0x48:0x4a], 'little'), data[2] * 512
    if data[header:header + 2] != HEADER or not 0x50 <= header < size <= len(data):
        return None
    return size


def _registers(data, start: int, table) -> dict[int, int]:
    """Return the value offsets of the power-on register list: 2-byte register, 4-byte value, 4-byte AND mask."""
    registers = {}
    position = start
    while register := int.from_bytes(data[position:position + 2], 'little'):
        if position + 10 > data[2] * 512 or register & 3 or len(registers) > 100:
            raise BiosError('Invalid Rage 128 register list')
        registers[register] = position + 2
        position += 10
    table('ASIC_Init', start, position + 2 - start)
    return registers


def add_fields(data, header: int, pcir: int, add, table) -> dict:
    def u16(offset: int) -> int:
        return int.from_bytes(data[offset:offset + 2], 'little')

    image = data[:data[2] * 512]
    add('pci.vendor_id', 'PCI identity', 'Vendor ID', pcir + 4, 2, editable=False)
    add('pci.device_id', 'PCI identity', 'Device ID', pcir + 6, 2, editable=False)
    for key, name, offset, copy in (('subsystem_id', 'Subsystem ID', header + 0x1e, 0x72),
                                    ('subsystem_vendor_id', 'Subsystem vendor ID', header + 0x1c, 0x70)):
        field = add('pci.' + key, 'PCI identity', name, offset, 2)
        field['minimum'] = 1
        if image[0x70:0x74] == image[header + 0x1c:header + 0x20]:
            field['aliases'] = [dict(offset=copy, size=2)]

    pll = table('PLL_Info', u16(header + 0x30), 0x32)
    found = list(CLOCKS.finditer(image))
    known = len(found) == 1
    for key, offset in (('mclk', 8), ('sclk', 10)) if known else ():
        call = found[0].end('set_' + key)
        routine = (call + u16(call - 2)) & 0xffff
        known &= u16(found[0].start(key)) == u16(pll + offset) and SET_PLL in image[routine:routine + 24]
    for key, name, column, limits in (('sclk', 'Core clock', 10, 0x1a), ('mclk', 'Memory clock', 8, 0x26)):
        field = add('boot.' + key, 'Boot clocks', name, found[0].start(key) if known else pll + column, 2, unit='10 kHz',
                    editable=known, **({} if known else dict(reason='The code that sets this clock is not recognized')),
                    description='Clock set at power-on. The PLL rounds it to steps of 1 or 2 MHz.' if known else None)
        if known:
            low, high = (int.from_bytes(data[pll + limits + at:pll + limits + at + 4], 'little') for at in (4, 8))
            field.update(aliases=[dict(offset=pll + column, size=2)], minimum=-(-low // 8), maximum=min(high, 0xffff))

    registers = _registers(data, u16(header + 0x0c), table)
    if {0x140, 0x144, 0x158} <= registers.keys():
        for key, register, low, bits, minimum, maximum, description in TIMINGS:
            field = add('memory.timings.' + key, 'Memory timings', NAMES.get(key) or timing_name(key), registers[register], 4,
                        low=low, bits=bits, description=description)
            field.update(minimum=minimum, maximum=maximum)
            if key == 'trefi':
                field['choices'] = [dict(value=value, label=label) for value, label in enumerate(REFRESH)]
            if key == 'tcl':
                field['aliases'] = [dict(offset=registers[other], size=4, low=at, bits=3) for other, at in ((0x158, 4), (0x140, 8))
                                    if int.from_bytes(data[registers[other]:registers[other] + 4], 'little') >> at & 7
                                    == field['value']]
        field = add('memory.type', 'Memory configuration', 'Memory type', registers[0x140], 4, bits=2, editable=False)
        field['choices'] = [dict(value=value, label=label) for value, label in
                            enumerate(('SDR SGRAM (1:1)', 'SDR SGRAM (2:1)', 'DDR SGRAM'))]

    modes = crt_modes.find_combios(image, header)
    controls = combios_controls.discover_display(image, len(image))
    combios_controls.add_fields(data, controls, add, records=crt_modes.available_rates(image, modes))
    if modes:
        table('CRTC_Info', modes['offset'], modes['count'] * modes['stride'])
        crt_modes.add_fields(image, modes, add, RAMDAC_LIMIT, crt_modes.pixel_clock_minimum(data, header, pll))
    return dict(modes=modes, radedit=controls)
