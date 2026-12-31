"""Run a COMBIOS image on a model of a Radeon, and compare how two images behave.

The model stores what the BIOS writes to the registers, and answers the reads that the BIOS waits for. It has no
display, memory chips or analog parts, so it finds broken code and wrong settings, but not unstable ones.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from functools import partial

from ...binary import BiosError
from ...rabit_integrity import checksums_match, stored_key
from .source import loaded_size

try:
    from unicorn import (UC_ARCH_X86, UC_HOOK_INSN, UC_HOOK_INTR, UC_MODE_16, Uc, UcError)
    from unicorn import x86_const
except ModuleNotFoundError:
    Uc = None

SYSTEM_BIOS = 0xf0000  # Only holds IRETs, and the place where calls end.
STACK = 0x7000
BUFFER = 0x5000  # Segment for the results of VBE calls
INSTRUCTIONS = 100_000_000  # Startup needs up to 60 million.
CRT, DVI = 0x02, 0x08  # Monitors in the BIOS scratch registers
SINGLE_LINK = 165  # MHz. DVI needs a second link above it.
POST_DIVIDERS = {0: 1, 1: 2, 2: 4, 3: 8, 4: 3, 5: 16, 6: 6, 7: 12}
REFERENCE = 2700  # 10 kHz. All known COMBIOS cards have a 27 MHz crystal.

MM_INDEX, MM_DATA, CLOCK_INDEX, CLOCK_DATA = 0x0, 0x4, 0x8, 0xc
SCRATCH_4, SCRATCH_5 = 0x20, 0x24
VIP_DATA, MEM_STATUS, GUI_STATUS = 0x84, 0x150, 0xe40
MC_INDEX, MC_DATA = 0x1f8, 0x1fc
BEAM = 0x5c
GENERAL, H_TOTAL, H_SYNC, V_TOTAL, V_SYNC, PITCH = 0x50, 0x200, 0x204, 0x208, 0x20c, 0x22c  # CRT controller
PINS = 0x1b4
GPIO = (0x60, 0x64, 0x68, 0x6c)
PIXEL_FORMATS = {2: 8, 3: 15, 4: 16, 5: 24, 6: 32}
KEEP = 0x8000  # Asks the BIOS to not clear the memory.
SUCCESS = 0x4f  # AX after a VBE call
VGA_INDEXES = (0x3c4, 0x3ce, 0x3d4)
TIMER_PORTS = range(0x40, 0x44)
FRAME_BUFFER = 0xe0000000
SCREEN = 0xa0000  # Where VGA programs see a part of it
# The memory model, and the sizes and positions of red, green and blue
COLORS = {8: (4, '000000000000'), 15: (6, '050a05050500'), 16: (6, '050b06050500'), 24: (6, '081008080800'), 32: (6, '081008080800')}


class Card:
    """A Radeon with an image in its ROM, and the parts of a PC that the BIOS uses.

    `buffer` is the place in the image where the BIOS keeps the timing of a digital panel. Some images have none.
    """

    def __init__(self, data: bytes, buffer: int | None = None) -> None:
        if Uc is None:
            raise BiosError('The emulator needs Unicorn. Install it with: pip install unicorn')
        self.buffer = buffer
        self.cpu = cpu = Uc(UC_ARCH_X86, UC_MODE_16)
        cpu.mem_map(0, 0x110000)
        cpu.mem_write(0xc0000, data[:loaded_size(data)].ljust(0x10000, b'\xff'))
        cpu.mem_write(SYSTEM_BIOS, b'\xcf' * 0x10000)
        for vector in range(256):
            cpu.mem_write(vector * 4, b'\x20\0\0\xf0')
        cpu.mem_write(0x410, b'\x21\0')
        cpu.mem_write(0x463, b'\xd4\x03')
        header, pci = (int.from_bytes(data[at:at + 2], 'little') for at in (0x48, 0x18))
        # An image that was read from memory after startup still has the I/O address of its card.
        address = int.from_bytes(data[header + 0x1a:header + 0x1c], 'little')
        self.io = address if not address & 0xff and 0x1000 <= address < 0xf000 else 0xe000
        self.config = bytearray(256)
        self.config[:6] = data[pci + 4:pci + 8] + b'\7\0'
        self.config[0x10:0x1c] = b''.join(value.to_bytes(4, 'little') for value in (FRAME_BUFFER | 8, self.io | 1, 0xfc000000))
        self.config_address = 0
        # The first Radeon has 32 PLL registers. The bits above select a byte.
        self.pll_mask = 0x1f if data[pci + 6:pci + 8] in (b'DQ', b'EQ', b'FQ', b'GQ') else 0x3f
        self.registers: defaultdict[int, int] = defaultdict(int, {
            0xf8: 64 << 20, 0xf10: FRAME_BUFFER, 0xf18: 0xfc000000})  # Startup replaces the memory size.
        self.pll: defaultdict[int, int] = defaultdict(int)
        self.controller: defaultdict[int, int] = defaultdict(int)
        self.memory: defaultdict[int, int] = defaultdict(int)
        self.vga: dict[tuple[int, int], int] = {}
        self.vga_index: dict[int, int] = {}
        self.attribute_data = False
        self.reads, self.beam, self.timer, self.timer_high = 0, 0, 0xffff, False
        self.log: list[tuple[str, int, int]] = []
        self.fault = ''
        cpu.hook_add(UC_HOOK_INSN, self._in, None, 1, 0, x86_const.UC_X86_INS_IN)
        cpu.hook_add(UC_HOOK_INSN, self._out, None, 1, 0, x86_const.UC_X86_INS_OUT)
        cpu.hook_add(UC_HOOK_INTR, self._interrupt)

    # ---- Registers of the card ----

    def read(self, address: int) -> int:
        if address == MM_DATA:
            index = self.registers[MM_INDEX]
            return self.memory[index & 0x7fffffff] if index >> 31 else self.read(index & ~3) if index != MM_DATA else 0
        if address == CLOCK_DATA:
            index = self.registers[CLOCK_INDEX] & self.pll_mask
            # The test counter always runs.
            return self.pll[index] & 0xffff | (self.reads * 21 & 255) * 0x1010000 if index == 0x13 else self.pll[index]
        if address == MC_DATA:
            return self.controller[self.registers[MC_INDEX] & 0x3f]
        if address == VIP_DATA:
            return 0xffffffff  # No TV encoder chip answers.
        if address == GUI_STATUS:
            return 0x140  # Idle, with a free FIFO
        if address == MEM_STATUS:
            return self.registers[address] | 0xf  # All channels are ready.
        if address == PINS:
            return 0xffffffff  # Nothing pulls the pins of the board down.
        if address == BEAM:
            self.beam += 9
            return self.beam  # Its position on the screen
        if address == 0xf00:
            return int.from_bytes(self.config[:4], 'little')
        value = self.registers[address]
        if address in GPIO:  # Lines are high unless the BIOS pulls them down. No monitor answers.
            driven = value >> 16 & 3
            return value & ~0x300 | (~driven | value) << 8 & 0x300
        return value

    def write(self, address: int, value: int, mask: int) -> None:
        def store(bank: defaultdict[int, int], index: int, name: str = '') -> None:
            bank[index] = bank[index] & ~mask | value & mask
            if name:
                self.log.append((name, index, bank[index]))

        if address == MM_DATA:
            index = self.registers[MM_INDEX]
            if index >> 31:
                store(self.memory, index & 0x7fffffff, 'memory')
            elif index & ~3 != MM_DATA:
                self.write(index & ~3, value, mask)
        elif address == CLOCK_DATA:
            if self.registers[CLOCK_INDEX] & 0x80:
                store(self.pll, self.registers[CLOCK_INDEX] & self.pll_mask, 'pll')
        elif address == MC_DATA:
            store(self.controller, self.registers[MC_INDEX] & 0x3f, 'mc')
        else:
            store(self.registers, address, '' if address in (MM_INDEX, CLOCK_INDEX, MC_INDEX) else 'mmio')

    # ---- Ports ----

    def _in(self, _cpu, port: int, size: int, _) -> int:
        if 0xcfc <= port < 0xd00:
            at = self.config_address & 0xfc
            value = int.from_bytes(self.config[at:at + 4], 'little') if self.config_address >> 8 & 0xffff == 0x100 else -1
            return value >> 8 * (port & 3) & (1 << 8 * size) - 1
        if self.io <= port < self.io + 0x100 and port % 4 + size <= 4:
            self.reads += 1
            return self.read(port - self.io & ~3) >> 8 * (port & 3) & (1 << 8 * size) - 1
        return sum(self._in_byte(port + index) << 8 * index for index in range(size))

    def _in_byte(self, port: int) -> int:
        self.reads += 1
        if self.io <= port < self.io + 0x100:
            return self.read(port - self.io & ~3) >> 8 * (port & 3) & 255
        if port in (0x3da, 0x3ba):
            self.attribute_data = False
            return (0, 9, 1, 8, 0xff)[self.reads % 5]  # Retrace bits change all the time.
        if port in (0x40, 0x42):
            self.timer_high = not self.timer_high
            return self.timer & 255 if self.timer_high else self.timer >> 8
        if port == 0x61:
            return self.reads * 37 & 255
        if port - 1 in VGA_INDEXES:
            return self.vga.get((port - 1, self.vga_index.get(port - 1, 0)), 0)
        if port == 0x3c1:
            return self.vga.get((0x3c0, self.vga_index.get(0x3c0, 0) & 31), 0)
        if port == 0x3c2:
            return 0x10 if self.reads & 1 else 0
        if port in (*VGA_INDEXES, 0x3c0):
            return self.vga_index.get(port, 0)
        port = 0x3c2 if port == 0x3cc else port
        return self.vga.get((port, 0), 1 if port == 0x3c2 else 0xff if port > 0x400 else 0)

    def _out(self, _cpu, port: int, size: int, value: int, _) -> None:
        value &= (1 << 8 * size) - 1
        if self.io <= port < self.io + 0x100:
            shift = 8 * (port & 3)
            self.write(port - self.io & ~3, value << shift, (1 << 8 * size) - 1 << shift)
            return
        if port == 0xcf8 and size == 4:
            self.config_address = value
            return
        if port == 0x43:  # Each time the BIOS looks at the timer, some time has passed.
            self.timer, self.timer_high = self.timer - 0x700 & 0xffff, False
        for index in range(size):
            self._out_byte(port + index, value >> 8 * index & 255)

    def _out_byte(self, port: int, value: int) -> None:
        if port in VGA_INDEXES:
            self.vga_index[port] = value
        elif port - 1 in VGA_INDEXES:
            self._out_vga(port - 1, self.vga_index.get(port - 1, 0), value)
        elif port == 0x3c0:
            if self.attribute_data:
                self._out_vga(0x3c0, self.vga_index[0x3c0] & 31, value)
            else:
                self.vga_index[0x3c0] = value
                self.log.append(('port', port, value))  # One bit turns the picture on.
            self.attribute_data = not self.attribute_data
        else:
            self.vga[port, 0] = value
            if port not in TIMER_PORTS:
                self.log.append(('port', port, value))

    def _out_vga(self, port: int, index: int, value: int) -> None:
        self.vga[port, index] = value
        self.log.append(('vga', port << 8 | index, value))

    # ---- Processor ----

    def register(self, name: str, value: int | None = None) -> int:
        number = getattr(x86_const, 'UC_X86_REG_' + name.upper())
        if value is not None:
            self.cpu.reg_write(number, value)
        return self.cpu.reg_read(number)

    def words(self, address: int, count: int) -> list[int]:
        raw = self.cpu.mem_read(address, 2 * count)
        return [int.from_bytes(raw[at:at + 2], 'little') for at in range(0, 2 * count, 2)]

    def _interrupt(self, cpu, number: int, _) -> None:
        if number in (0, 6):
            self.fault = 'division by zero' if number == 0 else 'unknown instruction'
            cpu.emu_stop()
            return
        offset, segment = self.words(number * 4, 2)
        if segment == SYSTEM_BIOS >> 4:
            done = number == 0x1a and self.register('ax') >> 8 == 0xb1 and self._pci_bios(self.register('ax') & 255)
            self.register('eflags', self.register('eflags') & ~1 | (not done))
            return
        stack = self.register('sp')
        for name in ('eflags', 'cs', 'ip'):
            stack = stack - 2 & 0xffff
            cpu.mem_write(self.register('ss') * 16 + stack, (self.register(name) & 0xffff).to_bytes(2, 'little'))
        for name, value in (('sp', stack), ('cs', segment), ('ip', offset)):
            self.register(name, value)

    def _pci_bios(self, function: int) -> bool:
        at = self.register('di') & 255
        if function == 1:
            for name, value in (('edx', 0x20494350), ('bx', 0x210), ('ax', 1)):
                self.register(name, value)
            return True
        if function == 2:
            self.register('bx', 0x100)
        elif 8 <= function <= 10:
            size = 1 << function - 8
            value = int.from_bytes(self.config[at:at + size], 'little')
            self.register('ecx', value | self.register('ecx') & ~((1 << 8 * size) - 1))
        elif 11 <= function <= 13:
            size = 1 << function - 11
            value = self.register('ecx') & (1 << 8 * size) - 1
            self.log.append(('config', at, value))
            if not 0x10 <= at < 0x28:
                self.config[at:at + size] = value.to_bytes(size, 'little')
        else:
            return False
        self.register('ax', function)  # AH = 0
        return True

    def call(self, segment: int, offset: int, **registers: int) -> None:
        """Call the BIOS, and wait until it returns."""
        self.log, self.fault = [], ''
        end = SYSTEM_BIOS + 0x10
        self.cpu.mem_write(STACK * 16 + 0xfff0, b'\x10\0\0\xf0\2\2')  # Return address, and flags for an IRET
        for name, value in {'ss': STACK, 'sp': 0xfff0, 'ds': 0x40, **registers, 'cs': segment}.items():
            self.register(name, value)
        try:
            self.cpu.emu_start(segment * 16 + offset, end, count=INSTRUCTIONS)
        except UcError as error:
            self.fault = str(error)
        at = self.register('cs') * 16 + self.register('ip')
        if self.fault or at != end:
            raise BiosError(f'{self.fault or "it does not end"} at {at - 0xc0000:#06x}')

    def start(self) -> None:
        self.call(0xc000, 3, ax=0x100)

    def int10(self, ax: int, **registers: int) -> int:
        """Call the video BIOS, and return AX."""
        offset, segment = self.words(0x40, 2)
        self.call(segment, offset, ax=ax, **registers)
        return self.register('ax')

    # ---- What the BIOS did ----

    @staticmethod
    def intact(old: bytes, new: bytes) -> bool:
        """Check the integrity data of a changed image."""
        return checksums_match(new) and bool(stored_key(new) or not stored_key(old))

    def connect(self, monitor: int) -> None:
        """Mark a monitor as found and in use, as the BIOS does at startup."""
        self.registers[SCRATCH_4] = monitor << 24 | monitor << 16 | monitor  # Old cards use the third byte.
        self.registers[SCRATCH_5] = monitor << 24

    def panel_only(self, mode: int) -> Timing | None:
        """Return the timing of a new mode if only a monitor with this resolution can show it."""
        return None

    def panel(self, timing: Timing) -> Card | None:
        """Return the card with a digital panel, if the emulator knows how to connect one to it."""
        if self.buffer is None:
            return None
        self.cpu.mem_write(0xc0000 + self.buffer, _panel(timing))
        self.connect(DVI)
        return self

    def vbe_modes(self) -> list[int]:
        self.controller_information()
        offset, segment = self.words(BUFFER * 16 + 14, 2)
        modes = self.words(segment * 16 + offset, 256)
        return modes[:modes.index(0xffff)] if 0xffff in modes else modes

    def controller_information(self) -> tuple[bytes, ...]:
        """Return the version, the capabilities, the memory size and the texts."""
        self.cpu.mem_write(BUFFER * 16, b'VBE2'.ljust(512, b'\0') + bytes(range(256)) * 2)
        if self.int10(0x4f00, es=BUFFER, di=0) != SUCCESS:
            raise BiosError('it has no VBE')
        data = bytes(self.cpu.mem_read(BUFFER * 16, 1024))
        if data[512:] != bytes(range(256)) * 2:
            raise BiosError('the answer is longer than the 512 bytes of the program')
        texts = []
        for at in (6, 22, 26, 30):
            offset, segment = self.words(BUFFER * 16 + at, 2)
            texts.append(bytes(self.cpu.mem_read(segment * 16 + offset, 256)).partition(b'\0')[0])
        return data[:6], data[10:14], data[18:22], *texts

    def mode_information(self, mode: int) -> bytes:
        self.cpu.mem_write(BUFFER * 16, bytes(256))
        if (result := self.int10(0x4f01, cx=mode, es=BUFFER, di=0)) != SUCCESS:
            raise Refused(f'the BIOS answers a question about it with {result:#06x}')
        return bytes(self.cpu.mem_read(BUFFER * 16, 256))

    def set_mode(self, mode: int, flags: int) -> None:
        if (result := self.int10(0x4f02, bx=mode | flags)) != SUCCESS:
            raise Refused(f'the BIOS refuses it with {result:#06x}')

    def current_mode(self) -> int:
        if (result := self.int10(0x4f03)) != SUCCESS:
            raise Refused(f'the BIOS answers with {result:#06x} when asked for the current mode')
        return self.register('bx')

    def screen(self) -> bytes:
        return bytes(self.cpu.mem_read(SCREEN, 0x20000))

    def spoil(self) -> None:
        """Put something into the memory of the screen, which setting a mode should clear."""
        self.cpu.mem_write(SCREEN, b'X' * 0x10000)

    def cleared(self, size: int) -> bool:
        return not any(self.screen()[:0x10000])

    def state(self) -> tuple:
        """Return what the last call wrote, and the variables of the BIOS."""
        # The address of the save table at 0x4a8 can change. Its segment cannot.
        return tuple(self.log), bytes(self.cpu.mem_read(0x449, 0x5f)), bytes(self.cpu.mem_read(0x4aa, 2))

    def scanout(self) -> tuple[int, int | None]:
        """Return how many pixels of the memory make a line, and the bits of a pixel."""
        return (self.registers[PITCH] & 0x7ff) * 8, PIXEL_FORMATS.get(self.registers[GENERAL] >> 8 & 15)

    def timing(self) -> Timing:
        """Return the picture that the CRT controller makes."""
        horizontal, vertical, h_sync, v_sync = (self.registers[address] for address in (H_TOTAL, V_TOTAL, H_SYNC, V_SYNC))
        divider = self.pll[4 + (self.registers[CLOCK_INDEX] >> 8 & 3)]
        reference = self.pll[3] & 0x3ff or 1
        return Timing(((horizontal >> 16 & 0x1ff) + 1) * 8, (vertical >> 16 & 0xfff) + 1, ((horizontal & 0x3ff) + 1) * 8,
                      (vertical & 0xfff) + 1,
                      REFERENCE * (divider & 0x7ff) / reference / POST_DIVIDERS.get(divider >> 16 & 7, 1) / 100,
                      ((h_sync >> 3 & 0x3ff) + 1) * 8, (h_sync >> 16 & 0x3f) * 8, (v_sync & 0xfff) + 1, v_sync >> 16 & 0x1f,
                      ''.join('-' if value >> 23 & 1 else '+' for value in (h_sync, v_sync)))


@dataclass(frozen=True)
class Timing:
    width: int
    height: int
    h_total: int
    v_total: int
    clock: float  # MHz
    h_sync_start: int
    h_sync_width: int
    v_sync_start: int
    v_sync_width: int
    polarity: str  # Of the horizontal and the vertical sync

    @property
    def rate(self) -> float:
        return self.clock * 1e6 / self.h_total / self.v_total

    def __str__(self) -> str:
        return f'{self.width}x{self.height} at {self.rate:.2f} Hz, {self.clock:.2f} MHz'


class Refused(BiosError):
    """The BIOS returned an error."""


@dataclass
class Report:
    """The result of a comparison. An image without problems behaves like the original, except for its new modes."""
    problems: list[str] = field(default_factory=list)
    passed: list[str] = field(default_factory=list)
    unchecked: list[str] = field(default_factory=list)
    timings: dict[int, tuple[Timing, int]] = field(default_factory=dict)  # Of the new modes, with their color depth


STALE = 'The integrity data does not match the image'
VGA_MODES = (0x03, 0x12, 0x13, 0x6a)


def _run(card: Card, action, *values, **registers) -> tuple:
    """Return the result, the registers and the effects of a call, or its error."""
    try:
        return action(*values, **registers), card.register('ax'), card.register('bx'), *card.state()
    except Refused as error:
        return error, str(error), *card.state()  # Errors are never equal, so the comparison uses their text.
    except BiosError as error:
        return error, str(error)


def _panel(timing: Timing) -> bytes:
    """Return the EDID timing of a digital panel."""
    blank, lines = timing.h_total - timing.width, timing.v_total - timing.height
    h_start, v_start = timing.h_sync_start - timing.width, timing.v_sync_start - timing.height
    h_width, v_width = timing.h_sync_width, timing.v_sync_width
    return round(timing.clock * 100).to_bytes(2, 'little') + bytes((
        timing.width & 255, blank & 255, timing.width >> 8 << 4 | blank >> 8,
        timing.height & 255, lines & 255, timing.height >> 8 << 4 | lines >> 8,
        h_start & 255, h_width & 255, (v_start & 15) << 4 | v_width & 15,
        h_start >> 8 << 6 | h_width >> 8 << 4 | v_start >> 4 << 2 | v_width >> 4, 0, 0, 0, 0, 0,
        0x18 | (timing.polarity[1] == '+') << 2 | (timing.polarity[0] == '+') << 1))


def check_image(old: bytes, new: bytes) -> list[str]:
    """Check what a system looks at before it runs an image."""
    if new[:2] != b'\x55\xaa' or not any(new[2:3]):
        return ['The image does not start with 55 AA and its size, so no system runs it']
    problems, size = [], new[2] * 512
    before, pci = (int.from_bytes(data[0x18:0x1a], 'little') for data in (old, new))
    if size > len(new):
        problems.append(f'The image says that it has {size:#x} bytes, but the file has {len(new):#x}')
    elif sum(new[:size]) % 256:
        problems.append('The checksum is wrong, so most systems do not run the image')
    if new[pci:pci + 4] != b'PCIR':
        return [*problems, 'The PCI data structure is missing']
    if old[before:before + 4] == b'PCIR' and any(new[pci + at:pci + end] != old[before + at:before + end] for at, end in ((0, 16), (20, 22))):
        problems.append('The PCI data structure has another device ID, class, length or code type')
    sizes = [(data[2], int.from_bytes(data[at + 16:at + 18], 'little')) for data, at in ((old, before), (new, pci))]
    if sizes[1][1] != sizes[0][1] and not 0 < sizes[1][1] * 512 <= len(new):
        problems.append(f'The PCI data structure has a wrong image size: {sizes[1][1] * 512:#x}')
    if sizes[0][0] == sizes[0][1] and sizes[1][0] != sizes[1][1]:
        problems.append('The sizes in rom_header and pci_data are different')
    return problems


def _difference(old: list[tuple[str, int, int]], new: list[tuple[str, int, int]]) -> str:
    """Describe how the register writes of two images differ."""
    if [write[:2] for write in old] != [write[:2] for write in new]:
        at = next((at for at, writes in enumerate(zip(old, new)) if writes[0][:2] != writes[1][:2]), min(len(old), len(new)))
        return f'{len(new)} writes instead of {len(old)}. The order is different from number {at + 1} on'
    changed = [f'{name} {index:#x}' for (name, index, value), other in zip(old, new) if value != other[2]]
    places = list(dict.fromkeys(changed))
    return f'{len(changed)} of {len(old)}, in {", ".join(places[:8])}' + (f' and {len(places) - 8} more registers' if len(places) > 8 else '')


def compare(old: bytes, new: bytes) -> Report:
    """Start both images, set every mode, and report each difference."""
    from ..decompile import decompile
    from ..scripts import discover
    discover(old)  # It raises an error for another kind of file.
    buffer = next((table['offset'] for table in decompile(new)['tables'] if table['name'] == 'panel_timing_buffer'), None) \
        if Uc is not None and not check_image(old, new) else None
    return compare_cards(old, new, partial(Card, buffer=buffer))


def compare_cards(old: bytes, new: bytes, card: Callable[[bytes], Card]) -> Report:
    report = Report()
    if Uc is not None and (problems := check_image(old, new)):
        return Report(problems)
    before, after = card(old), card(new)
    if new != old and not after.intact(old, new):  # Systems run it anyway.
        report.problems.append(STALE)
    try:
        before.start()
    except BiosError as error:
        raise BiosError(f'The emulator cannot start the original image: {error}') from None
    try:
        after.start()
    except BiosError as error:
        report.problems.append(f'Startup fails: {error}')
        return report
    if before.log != after.log:
        report.problems.append(f'Startup writes other register values: {_difference(before.log, after.log)}')
    else:
        report.passed.append(f'Startup writes the same {len(before.log)} register values')
    if before.cpu.mem_read(0xb8000, 4000) != after.cpu.mem_read(0xb8000, 4000):
        report.problems.append('The startup message is different')
    elif before.screen() != after.screen():
        report.problems.append('Startup leaves other data in the screen memory')

    for card in (before, after):
        card.connect(CRT)
    failed, changed, refused, broken = [], [], [], []
    for mode in VGA_MODES:
        results = [_run(card, card.int10, mode) for card in (before, after)]
        if results[0][1:] != results[1][1:]:
            (broken if isinstance(results[1][0], BiosError) and not isinstance(results[0][0], BiosError) else changed).append(mode)
        elif isinstance(results[0][0], BiosError):
            failed.append(mode)
    try:
        old_modes, new_modes = before.vbe_modes(), after.vbe_modes()
        if before.controller_information() != after.controller_information():
            report.problems.append('The VBE version, memory size or texts are different')
    except BiosError as error:
        report.problems.append(f'The list of VBE modes fails: {error}')
        return report
    if missing := [mode for mode in old_modes if mode not in new_modes]:
        report.problems.append('VBE modes are missing: ' + ', '.join(f'{mode:#x}' for mode in missing))
    if repeated := sorted({mode for mode in new_modes if new_modes.count(mode) > old_modes.count(mode) and new_modes.count(mode) > 1}):
        report.problems.append('VBE modes are listed twice: ' + ', '.join(f'{mode:#x}' for mode in repeated))
    common, crashed, linear = [mode for mode in dict.fromkeys(old_modes) if mode in new_modes], 0, []
    for mode in common:
        results = []
        for card in (before, after):
            information = _run(card, card.mode_information, mode)
            # The address of a routine can change. Its segment cannot.
            facts = information[0][:0xc] + information[0][0xe:] if isinstance(information[0], bytes) else None
            information = information[0], facts, *information[1:]
            results.append((information, _run(card, card.set_mode, mode, _linear(information[0]) | KEEP), _run(card, card.current_mode)))
        errors = [[call[0] for call in calls if isinstance(call[0], BiosError)] for calls in results]
        crashes = [any(not isinstance(error, Refused) for error in found) for found in errors]
        if [call[1:] for call in results[0]] != [call[1:] for call in results[1]]:
            (broken if errors[1] and not errors[0] else changed).append(mode)
        elif crashes[0]:
            failed.append(mode)
        elif errors[0] or results[0][2][0] & 0x1ff != mode:
            refused.append(mode)
        elif _linear(results[0][0][0]):
            linear.append(mode)
        crashed += crashes[1] and not crashes[0]
        if crashed == 3:  # Each one takes long.
            report.problems.append('Several VBE modes crash or do not end. The test stopped')
            return report

    # The comparison above keeps the memory, because clearing it takes long. One mode shows if it still works.
    if linear:
        results = []
        for card in (before, after):
            card.spoil()
            results.append((_run(card, card.set_mode, linear[-1], 0x4000)[1:], card.screen()))
        if results[0] != results[1]:
            report.problems.append(f'Setting mode {linear[-1]:#x} leaves other data in the screen memory')

    def names(modes: list[int]) -> str:
        return ', '.join(f'{mode:#x}' for mode in modes)

    if broken:
        report.problems.append(f'These modes no longer work: {names(broken)}')
    if changed:
        report.problems.append(f'These modes are different: {names(changed)}')
    if failed:
        report.problems.append(f'The emulator cannot check these modes, because they fail in both images: {names(failed)}')
    if refused:
        report.unchecked.append(f'Both images refuse these old VBE modes on the simulated monitor: {names(refused)}')
    if len(refused) == len(common):
        report.problems.append('No old VBE mode works in the emulator, so the test means nothing')
    if not broken and not changed and not failed:
        report.passed.append(f'{len(common) - len(refused)} old VBE modes and {len(VGA_MODES)} VGA modes work and write the same '
                             'register values')

    for mode in new_modes:
        if mode in old_modes:
            continue
        try:
            wanted = after.panel_only(mode)
            timing, depth = report.timings[mode] = (wanted, 0) if wanted else _check_new_mode(after, mode)
            where = ''
            if panel := after.panel(timing):
                try:
                    other, depth = _check_new_mode(panel, mode)
                    report.timings[mode] = timing, depth
                    # The code for panels can pick another clock divider. ATOMBIOS cards can also move the sync pulses.
                    if panel is not after:
                        other = replace(timing, width=other.width, height=other.height, h_total=other.h_total, v_total=other.v_total, clock=other.clock)
                    if replace(other, clock=timing.clock) != timing or abs(other.clock / timing.clock - 1) > .01:
                        raise BiosError(f'it is {other} instead of {timing}, or has another sync')
                    where = f', {"" if wanted else "also "}on a digital panel of this size'
                except BiosError as error:
                    if timing.clock <= SINGLE_LINK:
                        raise BiosError(f'on a digital panel, {error}') from None
                    report.unchecked.append(f'New VBE mode {mode:#x} does not work on the simulated digital panel: {error}')
                finally:
                    after.connect(CRT)
            report.passed.append(f'New VBE mode {mode:#x}: {timing}, {depth} bpp{where}')
        except BiosError as error:
            report.problems.append(f'New VBE mode {mode:#x}: {error}')
    return report


def _linear(information: object) -> int:
    """Ask for a linear frame buffer if there is one."""
    return 0x4000 if isinstance(information, bytes) and information[0] & 0x80 else 0


def _check_new_mode(card: Card, mode: int) -> tuple[Timing, int]:
    """Set a mode and compare the registers with what the BIOS says about it."""
    information = card.mode_information(mode)
    pitch, width, height = (int.from_bytes(information[at:at + 2], 'little') for at in (0x10, 0x12, 0x14))
    depth = information[0x19]
    if not information[0] & 1:
        raise BiosError('the BIOS says that the card or the monitor does not support it')
    # Setting a mode normally clears the memory, with code that the comparison of the old modes skips.
    card.spoil()
    card.set_mode(mode, _linear(information))
    if not card.cleared(pitch * height):
        raise BiosError('the old picture stays in the memory')
    timing, (pixels, shown) = card.timing(), card.scanout()
    if (found := card.current_mode() & 0x1ff) != mode:
        raise BiosError(f'the BIOS then reports mode {found:#x}')
    if (timing.width, timing.height) != (width, height):
        raise BiosError(f'the picture is {timing.width}x{timing.height} instead of {width}x{height}')
    if depth == 16 and information[0x21] == 5:  # Some BIOSes count the unused bit.
        depth = 15
    if shown != depth:
        raise BiosError(f'the card shows {shown} bpp instead of {depth}')
    if (information[0x1b], information[0x1f:0x25].hex()) != COLORS[depth]:
        raise BiosError(f'the BIOS describes other colors than those of {depth} bpp')
    if _linear(information) and information[0x28:0x2c] != FRAME_BUFFER.to_bytes(4, 'little'):
        raise BiosError('the BIOS gives a wrong address of the frame buffer')
    if pixels < width or pixels * ((depth + 7) // 8) != pitch:
        raise BiosError(f'a line has {pitch} bytes for programs, but {pixels} pixels of {depth} bits on the card')
    if not (width <= timing.h_sync_start < timing.h_sync_start + timing.h_sync_width <= timing.h_total
            and height <= timing.v_sync_start < timing.v_sync_start + timing.v_sync_width <= timing.v_total):
        raise BiosError('the sync pulse is missing, or not between two lines or pictures')
    if not 48 <= timing.rate <= 201:
        raise BiosError(f'it runs at {timing.rate:.2f} Hz')
    return timing, depth
