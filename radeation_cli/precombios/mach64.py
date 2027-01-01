"""Clocks, memory timings and display settings of mach64 BIOSes: 264CT, 264VT, and 3D Rage to Rage XL and Rage Mobility."""
import base64
import hashlib
import re
from dataclasses import dataclass

from ..combios import controls as combios_controls
from .. import crt_modes
from . import vga_modes
from ..binary import BiosError
from ..gcn import encode_field
from ..gcn_fields import Fields

SCHEMA = 'atombios-mach64-v1'

# Chip families by byte 0x43 of the BIOS
MACH64_CT, LT_PRO, RAGE_XL = 0x30, 0x50, 0x60
# The other families are 0x3c for 3D Rage to Rage Pro and 0x40 for the 264VT. Only the PCI ID tells a Rage Pro from a Rage II.
RAGE_PRO = {0x4742, 0x4744, 0x4749, 0x4750, 0x4751}

# Register writes at power-on: MEM_CNTL (0xB0), EXT_MEM_CNTL (0xAC) and the start of 0xD0.
# The LT Pro and Rage Mobility lists have one byte for each register offset, the others have two.
REGISTERS = re.compile(rb'\xb0(\0?)(?P<b0>..)\xb2\1(?P<b2>..)\xac\1(?P<ac>..)\xae\1(?P<ae>..)(?:[\x34\x36]..){0,2}\xd0\1', re.DOTALL)
# The same for the 3D Rage and the 264VT, which have no EXT_MEM_CNTL. The 3D Rage list holds I/O ports.
VT_REGISTERS = re.compile(rb'(?:\xec\x52(?P<b0>..)\xee\x52(?P<b2>..)\xec\x66|'
                          rb'\xb0\0(?P<vt_b0>..)\xb2\0(?P<vt_b2>..)\xd0\0)', re.DOTALL)
# Some Rage Mobility BIOSes have two such lists and select the second one for 32-bit SDRAM.
MOBILITY_LISTS = re.compile(rb'\xbf(..)(?:\x2e\x80\x3e..\0\x74.\x2e\x80\x3e..\0|\xe8..)\x74\x03\xbf(..)', re.DOTALL)
# Rage XL: one 14-byte entry for each memory configuration that the BIOS tries.
# MEM_CNTL is at +4, EXT_MEM_CNTL at +8 and the memory type at +12.
XL_MEMORY = re.compile(rb'\$MEM(?P<size>[\x0e\x1c\x2a\x38])\0')
# Other Rage XL BIOSes have a script that writes the same values.
XL_MEMORY_SCRIPT = re.compile(rb'\x34....\x0b\xb0(?P<b0>....)\x0b\xac(?P<ac>....)\x54\xe4\xf0(?P<type>.)', re.DOTALL)

# Power-on PLL setup: PLL_EXT_CNTL, the engine PLL if it is separate, and the memory PLL.
CLOCKS = re.compile(rb'\xb8(?P<divider>.)\x2c\xe8..(?:\xb8.\x5c\xe8..(?:\x73\x02\xb0.\xe8..)?)?(?:\xbb(?P<sclk>..)\xe8(?P<engine>..))?'
                    rb'\xb8\x54\x0c\xe8..\xbb(?P<mclk>..)\xb1(?P<post>[\x01\x02])\xe8(?P<memory>..)\xb8(?P<source>.)\x0c', re.DOTALL)
# The same setup of a Rage XL whose BIOS runs a script for all registers except the memory PLL.
XL_SCRIPT_CLOCK = re.compile(rb'\x0c\x0b(?P<divider>\x0a)\x0c\x17\x03\x0c\x03\x54.{1,64}\x0c\x03(?P<source>\x44)\x0c.{1,192}'
                             rb'(?P<setup>\x56\x1e\x0e\x1f)\xbe..\xfc\xe8..\x1f\x5e\xbb(?P<mclk>..)\xb1(?P<post>\x02)\xe8(?P<memory>..)', re.DOTALL)
# Rage Mobility: one PLL. Its routine sets half of the memory clock with a feedback multiplier of 4.
# The clock is a constant here, or a variable in the BIOS image.
MOBILITY_CLOCK = re.compile(rb'(?:\xb8.\x2c|\x2e\xa0..\xb4\x2c)\xe8..\xe8..\x2e\xa0..\xb4\xa4\x50\x24\x07\xb5\xf8\xe8..\x58\xe8..'
                            rb'\xb8\x03\x5c\xe8..\xb8.\x0c\xe8..(?:\xbb(?P<mclk>..)|\x2e\x8b\x1e(?P<variable>..))'
                            rb'\x50\xe8..\x8a\xc8\x58\xe8(?P<memory>..)(?:\xb8[\x44\x4c]\x0c|\x2e\xa0..\xc0\xe0\x04\x0c\x0c\xb4\x0c)', re.DOTALL)
# Later clock changes and display FIFO setup of the Rage Mobility. Each has one clock for 64-bit and one for 32-bit memory.
MOBILITY_RESTORE = re.compile(rb'\x50\xbb(..)\xb0\x01\x2e\x80\x3e..\0\x74\x05\xbb(..)\xb0\x01\xe8..\x58\xe9(?P<entry>..)', re.DOTALL)
MOBILITY_RESTORE_VARIABLE = re.compile(rb'\x50\x2e\x8b\x1e(?P<variable>..)\x2e\xa0..\xe8..\x58\xe9(?P<entry>..)', re.DOTALL)
MOBILITY_FIFO = re.compile(rb'\xf6\xe4\xba(..)\x2e\x80\x3e..\0\x74(?:\x03\xba(..)|\x05\x2e\x8b\x16(?P<variable>..))\xf7\xe2', re.DOTALL)
MOBILITY_RESUME = re.compile(rb'\xbb(..)\x2e\x8a\x0e..\x80\xe1\x07\xe8(?P<entry>..)', re.DOTALL)
# 3D Rage and 264VT: one PLL, whose routine selects the output divider.
SINGLE_CLOCK = re.compile(rb'\xb8\0\x2c\xe8..\xbb(?P<mclk>..)\xe8(?P<memory>..)\xb8\x0b\x14\xe8', re.DOTALL)
# 264CT: a routine sets the only PLL. Mode sets call it again if bit 0 of AL allows the full clock.
CT_CLOCK = re.compile(rb'\x53(?:\xbb..)?\xbb(?P<mclk>..)\xe8(?P<memory>..)\x5b', re.DOTALL)
CT_LATER = re.compile(rb'\xbb(?P<mclk>..)(?:[\xe8\xeb]|\xa8\x01[\x74\x75])', re.DOTALL)
# Pixel clocks of the 264CT: the 4 entries that the BIOS loads at power-on, and their limits. The 16 for VGA modes follow.
CT_SOURCES = re.compile(rb'\xbb(?P<table>..)\xb9\x04\0\x53\x51\x2e\x8b\x1f\xe8', re.DOTALL)
CT_SOURCE_LIMITS = re.compile(rb'\x81\xfb(?P<minimum>\xfa\x03)\x77.{1,20}?\x81\xfb(?P<maximum>..)\x72\x03\xbb(?P=maximum)', re.DOTALL)
CT_REGISTERS = re.compile(rb'\xec\x52(?P<b0>..)\xec\x66', re.DOTALL)
# Start of the routines that set one PLL: limit BX to the PLL range, then call the feedback calculation.
# Some halve BX first, always or if PLL_EXT_CNTL selects a feedback multiplier of 4. Some first reset the PLL.
SET_PLL = re.compile(rb'(?:\xb0\x2c\xe8..\xa8\x08\x74\x02\xd1\xeb|(?P<half>(?:\x2e\xf6\x06..\x08\x74\x02)?\xd1\xeb))?'
                     rb'\x81\xfb(?P<minimum>..)\x77\x03\xbb(?P=minimum)\x81\xfb(?P<limit>..)\x72\x03\xbb(?P=limit)'
                     rb'(?:\xe8..\x81\xc2\xd1\0\xec\x24\xfc\x0c\x01\xee\x24\xfc\xee\x24\xfc\x0c\x02\xee)?'
                     rb'\xe8(?P<feedback>..)', re.DOTALL)
# Code before such a routine that reads the output divider from PLL_GEN_CNTL. Later clock changes start here.
READ_DIVIDER = re.compile(rb'\xb0\x0c\xe8..\xc0\xe8\x04\x24\x07\x8a\xc8', re.DOTALL)
# Reduced memory and core clocks that some LT Pro BIOSes select to save power. Edits leave them unchanged.
REDUCED_CLOCKS = re.compile(rb'\xf6\xc1\x01\x75.\xbb(..)\xe8..\xbb(..)\xe8', re.DOTALL)
# Display FIFO setup of VGA modes with a fixed memory clock. Other modes and BIOSes read the clock from the PLL.
FIFO_CLOCK = re.compile(rb'\xf6\xe4\xba(?P<mclk>..)\xf7\xe2\x52\x50\x66\x58\xc3', re.DOTALL)

FLAG = ('Off', 'On')
MEMORY_TYPES = {4: '64-bit SDRAM', 5: 'SGRAM', 6: '32-bit SDRAM'}
REFRESH = ('10-43 MHz', '44-49 MHz', '50-54 MHz', '55-65 MHz', '66-74 MHz', '75-79 MHz', '80-100 MHz', '100 MHz and above')
# From the table that the Rage Mobility BIOS uses when a driver changes the memory clock. Linux's atyfb has the same one.
XL_REFRESH = ('Below 50 MHz', '50-65 MHz', '66-74 MHz', '75-82 MHz', '83-89 MHz', '90-94 MHz', '95-99 MHz', '100-104 MHz',
              '105-109 MHz', '110-114 MHz', '115-119 MHz', '120-124 MHz', '125-132 MHz', '133-142 MHz', '143-165 MHz',
              '166 MHz and above')
LATCH = ('CAS feedback', 'HCLK feedback', 'Rising edge of XCLK', 'Falling edge of XCLK')
CYCLES = 'Register encoding. Memory clock cycles = value + 1.'
# Path, name, register half, low bit, bits, choices, description.
TIMINGS = (
    ('tcl', 'tCL', 'b0', 4, 2, (), 'Register encoding. For SDRAM and SGRAM the value is the CAS latency.'),
    ('trp', 'tRP', 'b0', 8, 2, (), CYCLES),
    ('trcd', 'tRCD', 'b0', 10, 2, (), CYCLES),
    ('twr', 'tWR', 'b0', 12, 1, (), CYCLES + ' ATI calls this field TCRD, the CAS to RAS delay of EDO memory.'),
    ('tras', 'tRAS', 'b2', 0, 3, (), CYCLES),
    ('trefi', 'tREFI', 'b2', 4, 3, REFRESH, 'Refresh rate, selected by the memory clock.'),
    ('latch', 'Read data latch', 'b0', 6, 2, LATCH, None),
)
PRO_TIMINGS = (
    ('tr2w', 'tR2W', 'b0', 13, 1, (), 'Register encoding. Idle cycles between a read and a write = value + 1.'),
    ('drive_mda', 'Data drive boost, MD 0-31 and 49-55', 'ae', 0, 1, FLAG, None),
    ('drive_mdb', 'Data drive boost, MD 32-48 and 56-63', 'ae', 1, 1, FLAG, None),
    ('delay_mde', 'Data output delay, even MD', 'ae', 2, 1, FLAG, None),
    ('delay_mdo', 'Data output delay, odd MD', 'ae', 3, 1, FLAG, None),
    ('drive_ma', 'Address drive boost', 'ae', 4, 1, FLAG, None),
    ('delay_ma', 'Address output delay', 'ae', 5, 1, FLAG, None),
)
# X.org's mach64 driver gives these fields of the Rage XL and Rage Mobility. ATI's guides do not cover them.
XL_TIMINGS = (
    ('tcl', 'tCL', 'b0', 4, 2, (), 'Register encoding.'),
    ('trp', 'tRP', 'b0', 8, 2, (), CYCLES),
    ('trcd', 'tRCD', 'b0', 10, 2, (), CYCLES),
    ('tr2w', 'tR2W', 'b0', 13, 1, (), 'Register encoding. Idle cycles between a read and a write = value + 1.'),
    ('twr', 'tWR', 'b0', 14, 2, (), 'Register encoding.'),
    ('tras', 'tRAS', 'b2', 0, 3, (), CYCLES),
    ('trefi', 'tREFI', 'b2', 4, 4, XL_REFRESH, 'Refresh rate, selected by the memory clock.'),
)
# ATI's guide for the 264VT and 3D RAGE (RRG-G02700).
VT_TIMINGS = (
    ('trefi', 'tREFI', 'b0', 11, 2, tuple(f'One refresh per {n} memory clocks' for n in (1024, 768, 512, 256)), None),
    ('trfc', 'tRFC', 'b0', 3, 4, (), CYCLES + ' 15 disables refresh.'),
    ('trp', 'tRP', 'b0', 9, 2, ('4 cycles', '3 cycles', '2 cycles', '1 cycle'),
     'On EDO and DRAM cards, bit 1 of the value selects 2 instead of 3 RAS cycles and bit 0 2 instead of 3 CAS cycles.'),
    ('trcd', 'tRCD', 'b0', 7, 2, ('4 cycles', '3 cycles', '2 cycles', '1 cycle'), 'Used by SDRAM cards.'),
    ('tras', 'tRAS', 'b0', 14, 2, ('4 cycles', '3 cycles', '6 cycles', '5 cycles'), 'Used by SDRAM cards.'),
)
# ATI's guide for the 264CT. The BIOS sets the low byte from the detected memory.
CT_TIMINGS = (
    ('trc', 'tRC', 'b0', 9, 2, ('7 cycles', '6 cycles, faster CAS', '6 cycles, faster RAS', '5 cycles'),
     'Length of a memory cycle outside page mode.'),
    ('trefi', 'tREFI', 'b0', 11, 2, (), 'Refresh rate. A higher value refreshes the memory more often.'),
)


@dataclass(frozen=True)
class MemoryPll:
    """Memory PLL of a BIOS that can change its output divider. Clocks use units of 10 kHz.

    Memory clock = 2 * reference * feedback / (reference divider * output divider)
    """
    reference: int
    reference_divider: int
    minimum: int
    maximums: dict[int, int]  # Highest memory clock of each output divider

    def output_divider(self, clock: int) -> int:
        """Return the output divider that keeps the PLL in its normal frequency range."""
        return 2 if clock <= self.maximums[2] else 1

    def feedback(self, clock: int, output_divider: int) -> int:
        """Return the feedback divider that the BIOS calculates, with the rounding of its code."""
        if output_divider == 1:
            return (self.reference_divider * clock + self.reference) // (2 * self.reference)
        doubled, remainder = divmod(2 * self.reference_divider * clock, self.reference)
        return (doubled + (doubled < 511 and remainder >= self.reference // 4)) // 2

    def clock(self, feedback: int, output_divider: int) -> float:
        return 2 * self.reference * feedback / (self.reference_divider * output_divider)


def memory_pll(document) -> MemoryPll | None:
    """Return the memory PLL if the BIOS limits the memory clock and an edit can remove that limit."""
    if document.get('format') != SCHEMA or not (clocks := document['bios']['clocks']) or not clocks['extendable']:
        return None
    values = {field['path']: field['value'] for field in document['fields']}
    reference, divider = values['pll.reference'], values['pll.reference_divider']
    # The BIOS caps the PLL at 235 MHz. An import checks the clock against the cap in the code.
    return MemoryPll(reference, divider, clocks['minimum'],
                     {2: clocks['sclk_maximum'], 1: min(23500, (511 * reference - 1) // divider)})


def _u16(data, offset: int) -> int:
    return int.from_bytes(data[offset:offset + 2], 'little')


def _target(data, call: int) -> int:
    """Return the target of a call or jump."""
    if data[call] == 0xeb:
        return call + 2 + (data[call + 1] ^ 0x80) - 0x80
    return (call + 3 + _u16(data, call + 1)) & 0xffff


def supports(data) -> bool:
    """Whether this is a PCI BIOS of the 264CT or a later mach64. The chip family is at 0x40."""
    pcir = _u16(data, 0x18)
    return (data[:2] == b'\x55\xaa' and data[0x30:0x3a] == b' 761295520' and data[0x40:0x42] == b'3?'
            and data[pcir:pcir + 6] == b'PCIR\x02\x10')


def _direct_feedback(reference: int, divider: int) -> bytes:
    """Return code that calculates the memory PLL feedback for an output divider of 1.

    The original code doubles the clock for its output divider of 2, so the 8-bit feedback overflows at 118 MHz.
    This is the routine of the "118MHzFix" BIOS from https://www.vogons.org/download/file.php?id=251407.
    """
    return (b'\x8b\xc3\xba' + divider.to_bytes(2, 'little') + b'\xf7\xe2\x05' + reference.to_bytes(2, 'little')
            + b'\x83\xd2\0\xbb' + (2 * reference).to_bytes(2, 'little') + b'\xf7\xf3\x8a\xd8\x8a\xf9\xc3')


def _free_space(image, size: int) -> int | None:
    """Find room for a routine in the padding before the checksum byte."""
    end = len(image) - 1
    start = (len(image[:end].rstrip(b'\xff')) + 15) & ~15
    # Larger images clear their upper part after power-on.
    return start if len(image) == 0x8000 and start + size <= end else None


def _calculates_feedback(image, table: int, start: int) -> bool:
    """Whether the routine at start multiplies the clock by the reference divider and divides by the reference."""
    return (b'\xb8' + image[table + 10:table + 12] + b'\xf7\xe3\xbb' + image[table + 8:table + 10]
            + b'\xf7\xf3\x3d\xff\x01') in image[start:start + 0xc0]


def _copies(image, constant: int, body: int, column: int) -> list[int]:
    """List a clock constant at power-on, those passed to the same routine later, and the frequency table."""
    entries = [body - 2, body]
    if READ_DIVIDER.fullmatch(image, body - 12, body):
        entries.append(body - 12)
    reduced = {match.start(group) for match in REDUCED_CLOCKS.finditer(image) for group in (1, 2)}
    later = {i - 2 for i in range(3, len(image) - 2) if image[i] in (0xe8, 0xe9, 0xeb) and image[i - 3] == 0xbb
             and _target(image, i) in entries}
    return sorted({constant, *later} - reduced) + [column]


def _find_single_clock(image, table: int) -> dict | None:
    found = list(SINGLE_CLOCK.finditer(image))
    if len(found) != 1:
        return None
    routine = _target(image, found[0].start('memory') - 1)
    code = SET_PLL.match(image, routine)
    if code is None or code['half'] or not _calculates_feedback(image, table, _target(image, code.start('feedback') - 1)):
        return None
    mclk = _copies(image, found[0].start('mclk'), routine, table + 18) + [table + 16]
    if len({_u16(image, offset) for offset in mclk}) > 1:
        return None
    return dict(sclk=[], mclk=mclk, core=[], core_ratio=[1, 1], minimum=_u16(code['minimum'], 0) + 1, sclk_maximum=0,
                mclk_maximum=min(_u16(code['limit'], 0), (511 * _u16(image, table + 8) - 1) // _u16(image, table + 10)),
                extendable=False)


def _find_ct_clock(image, table: int) -> dict | None:
    found = [match for match in CT_CLOCK.finditer(image) if SET_PLL.match(image, _target(image, match.start('memory') - 1))]
    if len(found) != 1:
        return None
    code = SET_PLL.match(image, _target(image, found[0].start('memory') - 1))
    if code['half'] or not _calculates_feedback(image, table, _target(image, code.start('feedback') - 1)):
        return None
    clock = found[0]['mclk']
    # The frequency table for drivers can have other clocks. Lower clocks for some chips and modes stay unchanged.
    # The routine itself contains its limits, which can equal the clock.
    first = found[0].start('mclk')
    mclk = [first] + [match.start('mclk') for match in CT_LATER.finditer(image) if match['mclk'] == clock
                      and match.start('mclk') != first and not code.start() <= match.start() < code.end()]
    mclk += [offset for offset in (table + 16, table + 18) if image[offset:offset + 2] == clock]
    return dict(sclk=[], mclk=mclk, core=[], core_ratio=[1, 1], minimum=_u16(code['minimum'], 0) + 1, sclk_maximum=0,
                mclk_maximum=_u16(code['limit'], 0), extendable=False)


def _find_mobility_clock(image, table: int) -> dict | None:
    match, fifo = (list(pattern.finditer(image)) for pattern in (MOBILITY_CLOCK, MOBILITY_FIFO))
    restore = [found for pattern in (MOBILITY_RESTORE, MOBILITY_RESTORE_VARIABLE) for found in pattern.finditer(image)]
    if not len(match) == len(restore) == len(fifo) == 1:
        return None
    match, restore, fifo = match[0], restore[0], fifo[0]
    routine = _target(image, match.start('memory') - 1)
    code = SET_PLL.match(image, routine)
    # Later clock changes start with 7 more bytes, which read the output divider.
    if (code is None or not code['half'] or _target(image, restore.start('entry') - 1) != routine - 7
            or not _calculates_feedback(image, table, _target(image, code.start('feedback') - 1))):
        return None
    mclk, core = [table + 18, fifo.start(1)], [table + 16]
    mclk += [found.start(1) for found in MOBILITY_RESUME.finditer(image) if _target(image, found.start('entry') - 1) == routine]
    mclk += [match.start('mclk')] if match['mclk'] else []
    mclk += [fifo.start(2)] if fifo[2] else []
    # The clock variable is part of the image, so it also has the clock.
    variables = {_u16(found['variable'], 0) for found in (match, restore, fifo) if found.groupdict().get('variable')}
    if len(variables) > 1 or bool(variables) != (restore.re is MOBILITY_RESTORE_VARIABLE):
        return None
    mclk += variables or [restore.start(1), restore.start(2)]
    if any(offset + 2 > len(image) or image[offset:offset + 2] != image[table + 18:table + 20] for offset in mclk):
        return None
    if variables:
        # Code for the board's memory can store the clocks again. The first store has the normal clocks.
        # Some BIOSes have lower clocks for certain boards or power states. Edits leave them unchanged.
        memory, engine = (table + 18).to_bytes(2, 'little'), (table + 16).to_bytes(2, 'little')
        variable = variables.pop().to_bytes(2, 'little')
        for offsets, before, after in ((mclk, b'\x2e\xc7\x06' + variable, b''), (mclk, b'\x2e\xc7\x06' + memory, b''),
                                       (mclk, b'\xbb', b'\xb1.\xb5.\xb2.\x2e\xc7\x06' + re.escape(engine)),
                                       (core, b'\x2e\xc7\x06' + engine, b'')):
            store = re.search(re.escape(before) + b'(..)' + after, image, re.DOTALL)
            if store and store[1] == image[offsets[0]:offsets[0] + 2]:
                offsets.append(store.start(1))
    reference, divider = _u16(image, table + 8), _u16(image, table + 10)
    return dict(sclk=[], mclk=mclk, core=core, core_ratio=[2, 3], minimum=2 * (_u16(code['minimum'], 0) + 1),
                sclk_maximum=0, mclk_maximum=2 * ((512 * reference - 1) // (2 * divider)), extendable=False)


def _find_clocks(image, table: int) -> dict | None:
    """Find every copy of the engine and memory clocks. Return None for unknown clock code."""
    found = [*CLOCKS.finditer(image), *XL_SCRIPT_CLOCK.finditer(image)]
    if len(found) != 1:
        return None if found else (_find_single_clock(image, table) or _find_mobility_clock(image, table)
                                      or _find_ct_clock(image, table))
    match = found[0]
    shared = match.re is XL_SCRIPT_CLOCK or match['sclk'] is None
    # One PLL can also run the core at 1/4 and the memory at 1/3 of its output. BX is then the core clock.
    # The Rage XL runs the core at 1/3 and the memory at 1/4. BX is then the memory clock.
    setup = (match['post'], match['source'], match['divider']) if shared else None
    split, xl = setup == (b'\2', b'\x24', b'\x0c'), setup == (b'\2', b'\x44', b'\x0a')
    if not split and not xl and (match['post'] != b'\1' or match['source'] != (b'\x14' if shared else b'\x64')
                                 or match['divider'] not in (b'\0', b'\1')):
        return None
    reference, divider = _u16(image, table + 8), _u16(image, table + 10)

    def routine(name: str) -> tuple[int, re.Match | None]:
        start = _target(image, match.start(name) - 1)
        body = start + 2 if image[start:start + 2] == b'\xb1' + match['post'] else start
        return body, SET_PLL.match(image, body)

    memory, code = routine('memory')
    if code is None or bool(code['half']) != (split or xl) or not shared and routine('engine')[1] is None:
        return None
    call = code.start('feedback') - 1
    feedback = _target(image, call)
    direct = _direct_feedback(reference, divider)
    standard = feedback
    if match['divider'] == b'\0':
        if shared or image[feedback:feedback + len(direct)] != direct:
            return None
        standard = _target(image, routine('engine')[1].start('feedback') - 1)
    if not _calculates_feedback(image, table, standard):
        return None
    sclk = [] if shared else _copies(image, match.start('sclk'), routine('engine')[0], table + 16)
    mclk = _copies(image, match.start('mclk'), memory, table + 18) + ([table + 16] if shared and not xl else [])
    core = [table + 16] if xl else []
    if split:
        core, mclk = [offset for offset in mclk if offset != table + 18], [table + 18]
        # The original BIOS passes the memory clock to the later calls, which raises both clocks by a third.
        # An edit replaces it with the core clock, so that the BIOS keeps the requested clocks.
        value = _u16(image, table + 18)
        if (any(_u16(image, offset) != value * 3 // 4 for offset in (match.start('mclk'), table + 16))
                or any(_u16(image, offset) not in (value, value * 3 // 4) for offset in core)):
            return None
    if any(len({_u16(image, offset) for offset in offsets}) > 1 for offsets in (sclk, mclk)):
        return None
    mclk += [fifo.start('mclk') for fifo in FIFO_CLOCK.finditer(image)]
    highest = (512 * reference - 1) // (2 * divider)
    # At the limit itself, the feedback calculation switches to another output divider.
    minimum = _u16(code['minimum'], 0) + 1
    if split:
        minimum, highest = (8 * minimum + 2) // 3, (highest * 4 + 3) // 3
    elif xl:
        minimum *= 2
    # The feedback divider is 8 bits. Its input is rounded.
    extended = min(_u16(code['limit'], 0), (511 * reference - 1) // divider)
    return dict(sclk=sclk, mclk=mclk, core=core, core_ratio=[4, 3] if xl else [3, 4],
                divider=match.start('divider'), call=call, standard=standard,
                direct=direct.hex(), minimum=minimum, sclk_maximum=highest,
                mclk_maximum=extended if match['divider'] == b'\0' else highest,
                extendable=not shared and (feedback != standard or _free_space(image, len(direct)) is not None))


def _find_timings(image, family: int, device: int) -> dict | None:
    """Find the memory register values, listed by register half, and the timing fields of this chip.

    There is one set of values, or one for each memory type if they differ.
    """
    def layout(kind: str, regions: list[tuple[int, int]], *sets: dict) -> dict:
        return dict(kind=kind, regions=regions, sets=sets)

    def registers(found: re.Match, prefix: str = '', names=('b0', 'b2', 'ac', 'ae'), **label) -> dict:
        return {name: [found.start(prefix + name)] for name in names} | label

    lists = list(REGISTERS.finditer(image))
    regions = [(found.start(), len(found[0])) for found in lists]
    if len(lists) == 1:
        # X.org's driver gives the later 264VT, 264LT and Rage LT the memory fields of the Rage II.
        # The Rage Pro has the same fields and some more, so an unknown chip shows those of the Rage II.
        kind = 'xl' if family == RAGE_XL else 'pro' if family == LT_PRO or device in RAGE_PRO else 'ii'
        return layout(kind, regions, registers(lists[0]))
    if len(lists) == 2 and family == RAGE_XL:
        # The pointers in the code are 6 bytes before MEM_CNTL.
        selected = [[_u16(found[group], 0) + 6 for group in (1, 2)] for found in MOBILITY_LISTS.finditer(image)]
        if selected != [[found.start() for found in lists]]:
            return None
        return layout('xl', regions, registers(lists[0], type=4, label='64-bit SDRAM or SGRAM'),
                      registers(lists[1], type=6, label=MEMORY_TYPES[6]))
    lists = list(VT_REGISTERS.finditer(image))
    if len(lists) == 1:
        found = lists[0]
        return layout('vt', [(found.start(), len(found[0]))], registers(found, '' if found['b0'] else 'vt_', ('b0', 'b2')))
    lists = list(CT_REGISTERS.finditer(image))
    if len(lists) == 1 and family == MACH64_CT:
        return layout('ct', [(lists[0].start(), len(lists[0][0]))], registers(lists[0], names=('b0',)))
    # Offsets of MEM_CNTL, EXT_MEM_CNTL and the memory type of each memory configuration
    entries = []
    if family == RAGE_XL:
        tables, script = list(XL_MEMORY.finditer(image)), list(XL_MEMORY_SCRIPT.finditer(image))
        if len(tables) == 1 and not script:
            start, size = tables[0].end(), tables[0]['size'][0]
            entries = [(at + 4, at + 8, at + 12) for at in range(start, start + size, 14) if start + size <= len(image)]
            regions = [(start - 6, size + 6)]
        elif script and not tables:
            entries = [(found.start('b0'), found.start('ac'), found.start('type')) for found in script]
            regions = [(found.start(), len(found[0])) for found in script]
    if entries:
        def timings(entry: tuple[int, int, int]) -> tuple[int, ...]:
            b0, ac, _ = entry
            return image[b0] & 0xf0, *image[b0 + 1:b0 + 4], *image[ac:ac + 4]

        # Entries with the same timings differ in the memory size. Edit their timings together.
        types = {image[entry[2]]: timings(entry) for entry in entries}
        if len({timings(entry) for entry in entries}) == 1:
            return layout('xl', regions, dict(b0=[b0 for b0, _, _ in entries], b2=[b0 + 2 for b0, _, _ in entries]))
        if all(timings(entry) == types[image[entry[2]]] for entry in entries):
            return layout('xl', regions, *(
                dict(type=kind, label=MEMORY_TYPES.get(kind, f'memory type {kind}'),
                     b0=[b0 for b0, _, at in entries if image[at] == kind],
                     b2=[b0 + 2 for b0, _, at in entries if image[at] == kind]) for kind in sorted(types)))
    return None


def _parse(data) -> tuple[dict, list[dict]]:
    family, device = data[0x43], _u16(data, _u16(data, 0x18) + 6)
    size = data[2] * 512
    if not 0x8000 <= size <= len(data) or sum(data[:size]) % 256:
        raise BiosError('The Rage BIOS is truncated or has an invalid checksum')
    image = data[:size]
    header = _u16(image, 0x48)
    table = _u16(image, header + 16)
    if not header or not table or table + 32 > size or not _u16(image, table + 8) or not _u16(image, table + 10):
        raise BiosError('Missing Rage BIOS frequency table')
    fields = Fields(image)

    def add(path, group, name, offsets, size=2, choices=(), minimum=None, **kwargs) -> dict:
        item = fields.add(path, group, name, offsets[0], size, **kwargs)
        if len(offsets) > 1:
            item['aliases'] = [dict(offset=offset) for offset in offsets[1:]]
        if choices:
            item['choices'] = [dict(value=value, label=label) for value, label in enumerate(choices)]
        if minimum is not None:
            item['minimum'] = minimum
        return item

    clocks = _find_clocks(image, table)
    timings = _find_timings(image, family, device)
    unknown = 'The code that sets this clock is not recognized'
    for key, name, column in (('sclk', 'Core clock', 16), ('mclk', 'Memory clock', 18)):
        offsets = clocks[key] if clocks else []
        reason = (unknown if not clocks else 'The core runs at {}/{} of the memory clock'.format(*clocks['core_ratio']) if clocks['core']
                  else 'The core uses the memory clock')
        shown = clocks['mclk'][:1] if clocks and not clocks['core'] else [table + column]
        item = add('boot.' + key, 'Boot clocks', name, offsets or shown, unit='10 kHz',
                   editable=bool(offsets), **({} if offsets else dict(reason=reason)),
                   description='Clock set at power-on. The PLL rounds it to steps of about 0.5 MHz.' if offsets else None)
        if offsets:
            item.update(minimum=clocks['minimum'], maximum=clocks[key + '_maximum'])
    if clocks and clocks['extendable']:
        item = add('boot.mclk_divider', 'Boot clocks', 'Memory clock range', [clocks['divider']], 1, bits=3,
                   choices=('Extended, up to 235 MHz', 'Standard, up to 118 MHz'),
                   description='The standard memory PLL divides its output by 2 and cannot exceed 118 MHz. '
                               'Extended removes that divider and adds a small routine to the BIOS. '
                               'Use it for memory clocks above 118 MHz: below that, the PLL runs under the '
                               'frequency range that this BIOS uses for its pixel clocks.')
        item['allowed_values'] = [0, 1]
    definitions = dict(ii=TIMINGS, pro=TIMINGS + PRO_TIMINGS, vt=VT_TIMINGS, xl=XL_TIMINGS, ct=CT_TIMINGS)[timings['kind']] if timings else ()
    for registers in timings['sets'] if timings else ():
        prefix, group = 'memory', 'Memory timings'
        if 'type' in registers:
            prefix, group = f"memory.sets.{registers['type']}", f"Memory timings, {registers['label']}"
        for key, name, half, low, bits, choices, description in definitions:
            # Only the Pro guide documents where the memory's own CAS latency is stored.
            blocked = key == 'tcl' and (timings['kind'] != 'pro' or _u16(image, registers['ac'][0]) >> 10 & 3
                                        != _u16(image, registers['b0'][0]) >> 4 & 3)
            item = add(f'{prefix}.timings.{key}', group, name, registers[half], low=low, bits=bits,
                       choices=choices, description=description, editable=not blocked,
                       **(dict(reason='The matching memory mode register setting is unknown') if blocked else {}))
            if key == 'tcl' and not blocked:
                item['aliases'] = [dict(offset=registers['ac'][0], low=10)]
            if 'type' in registers:
                item['timing_sets'] = {prefix: registers['label']}
    add('pci.vendor_id', 'PCI identity', 'Vendor ID', [_u16(image, 0x18) + 4], editable=False)
    add('pci.device_id', 'PCI identity', 'Device ID', [_u16(image, 0x18) + 6], editable=False)
    add('pll.reference', 'PLL', 'Reference frequency', [table + 8], unit='10 kHz', editable=False)
    add('pll.reference_divider', 'PLL', 'Reference divider', [table + 10], editable=False)
    # The size in front of the header tells whether it has a subsystem ID.
    header_size = _u16(image, header - 2)
    if 68 <= header_size <= 0x80:
        for key, name, offset in (('subsystem_id', 'Subsystem ID', 64), ('subsystem_vendor_id', 'Subsystem vendor ID', 62)):
            # The Rage XL has a copy at a fixed place.
            copy = 0x4a + offset - 62
            offsets = [header + offset] + ([copy] if image[0x4a:0x4e] == image[header + 62:header + 66] else [])
            add('pci.' + key, 'PCI identity', name, offsets, minimum=1,
                description='Some BIOSes write this ID to the card at power-on if the board does not set one.')
    maximum = _u16(image, table + 4)
    add('pll.maximum_pixel_clock', 'PLL', 'Maximum pixel clock', [table + 4], unit='10 kHz', editable=False)
    sources, limits = vga_modes.find_sources(image, CT_SOURCES, 32), list(CT_SOURCE_LIMITS.finditer(image))
    if family == MACH64_CT and sources and len(limits) == 1:
        # The power-on entries are the first ones of the table.
        early = {f'pll.source.{index}': sources['table'] - 32 + 2 * index for index in range(4)}

        def add_source(path, group, name, offset, size, **kwargs) -> dict:
            copy = [early[path]] if path in early and _u16(image, early[path]) == _u16(image, offset) else []
            return add(path, group, name, [offset] + copy, size, **kwargs)

        vga_modes.add_sources(sources, add_source, _u16(limits[0]['minimum'], 0) + 1, _u16(limits[0]['maximum'], 0))
    modes = crt_modes.find_mach64(image)
    controls = combios_controls.discover_display(image, size)

    def add_one(path, group, name, offset, size, **kwargs) -> dict:
        return fields.add(path, group, name, offset, size, **kwargs)

    combios_controls.add_fields(image, controls, add_one, refresh=combios_controls.MACH64_REFRESH,
                                records=crt_modes.available_rates(image, modes))
    protected = [(0, 0x50), (_u16(image, 0x18), 24), (header, max(header_size, 26)), (table, 32)]
    if timings:
        protected += timings['regions']
    if modes:
        crt_modes.add_fields(image, modes, add_one, maximum)
        protected.append((modes['offset'], modes['count'] * modes['stride']))
    combios_controls.validate_regions(controls, protected)
    layout = dict(kind='MACH64', size=size, header=header, frequency_table=table,
                  memory_registers=timings and timings['regions'][0][0], clocks=clocks, modes=modes, display=controls)
    return layout, fields.items


def inspect_layout(data) -> dict:
    return _parse(data)[0]


def export_document(data) -> dict:
    layout, fields = _parse(data)
    return dict(format=SCHEMA, backend='independent',
                source=dict(sha256=hashlib.sha256(data).hexdigest(), size=len(data),
                            image_base64=base64.b64encode(data).decode()),
                bios=layout, fields=fields)


def source_bytes(document) -> bytes:
    from ..gcn import source_bytes as decode_source
    if not isinstance(document, dict) or document.get('format') != SCHEMA:
        raise BiosError(f'Expected an {SCHEMA} document')
    return decode_source(dict(document, format='atombios-bios-v2'))


def _set_range(result: bytearray, clocks: dict, extended: bool) -> None:
    """Install or remove the feedback calculation for an output divider of 1."""
    call, direct = clocks['call'], bytes.fromhex(clocks['direct'])
    if extended:
        target = _free_space(result, len(direct))
        result[target:target + len(direct)] = direct
    else:
        target = _target(result, call)
        result[target:target + len(direct)] = b'\xff' * len(direct)
        target = clocks['standard']
    result[call + 1:call + 3] = ((target - call - 3) & 0xffff).to_bytes(2, 'little')


def import_document(document, *, save_mode='lossless', timestamp=None, baseline=None) -> bytes:
    from ..rabit import _matches_export
    if save_mode != 'lossless' or timestamp is not None:
        raise BiosError('Rage BIOS imports support lossless saves without timestamps')
    data = source_bytes(document)
    if baseline is None:
        baseline = export_document(data)
    if not _matches_export(document, baseline):
        raise BiosError('BIOS source or field metadata changed; edit values in a complete export only')
    size = baseline['bios']['size']
    result = bytearray(data[:size])
    changed = set()
    for field, candidate in zip(baseline['fields'], document['fields']):
        value = candidate['value']
        if value == field['value'] and type(value) is type(field['value']):
            continue
        changed.add(field['path'])
        if field['path'].startswith('display.modes.'):
            continue
        if not field['editable']:
            raise BiosError(f"{field['path']} is read-only")
        if 'allowed_values' in field and value not in field['allowed_values']:
            raise BiosError(f"{field['path']} requires one of {field['allowed_values']}")
        for target in (field, *(dict(field, **alias) for alias in field.get('aliases', []))):
            start, end = target['offset'], target['offset'] + target['size']
            result[start:end], _ = encode_field(target, value, result[start:end])
    if not changed:
        return data
    crt_modes.import_fields(result, baseline['bios']['modes'], baseline['fields'],
                            [field['value'] for field in document['fields']])
    combios_controls.normalize(result, data, baseline['bios']['display'], changed)
    clocks = baseline['bios']['clocks']
    if 'boot.mclk' in changed:
        numerator, denominator = clocks['core_ratio']
        for offset in clocks['core']:
            result[offset:offset + 2] = (_u16(result, clocks['mclk'][0]) * numerator // denominator).to_bytes(2, 'little')
    if 'boot.mclk_divider' in changed:
        _set_range(result, clocks, extended=not result[clocks['divider']])
    result[-1] = (result[-1] - sum(result)) & 255
    # Some dumps of larger chips hold the BIOS twice.
    copies = 2 if data[size:2 * size] == data[:size] else 1
    output = bytes(result) * copies + data[copies * size:]
    refreshed = export_document(output)
    for field in refreshed['fields']:
        # The memory clock range decides the maximum clock, so check the clocks against the new BIOS.
        if field['path'].startswith('boot.') and 'maximum' in field and not (
                field['minimum'] <= field['value'] <= field['maximum']):
            hint = ('. Higher clocks need the extended memory clock range (boot.mclk_divider = 0)'
                    if field['path'] == 'boot.mclk' and field['maximum'] < field['value']
                    and refreshed['bios']['clocks']['extendable'] else '')
            raise BiosError(f"{field['path']} must be an integer in {field['minimum']}..{field['maximum']}{hint}")
    if [field['path'] for field in refreshed['fields']] != [field['path'] for field in baseline['fields']]:
        raise BiosError('Edits change the discovered BIOS layout')
    return output
