"""Run a COMBIOS image on a model of a Radeon, and compare how two images behave.

The model stores what the BIOS writes to the registers, and answers the reads that the BIOS waits for. It has no
display, memory chips or analog parts, so it finds broken code and wrong settings, but not unstable ones.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from ..binary import BiosError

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
POST_DIVIDERS = {0: 1, 1: 2, 2: 4, 3: 8, 4: 3, 5: 16, 6: 6, 7: 12}
REFERENCE = 2700  # 10 kHz. All known COMBIOS cards have a 27 MHz crystal.

MM_INDEX, MM_DATA, CLOCK_INDEX, CLOCK_DATA = 0x0, 0x4, 0x8, 0xc
SCRATCH_4, SCRATCH_5 = 0x20, 0x24
VIP_DATA, MEM_STATUS, GUI_STATUS = 0x84, 0x150, 0xe40
MC_INDEX, MC_DATA = 0x1f8, 0x1fc
H_TOTAL, V_TOTAL = 0x200, 0x208
PINS = 0x1b4
GPIO = (0x60, 0x64, 0x68, 0x6c)
VGA_INDEXES = (0x3c4, 0x3ce, 0x3d4)


class Card:
    """A Radeon with an image in its ROM, and the parts of a PC that the BIOS uses."""

    def __init__(self, data: bytes) -> None:
        if Uc is None:
            raise BiosError('The emulator needs Unicorn. Install it with: pip install unicorn')
        self.cpu = cpu = Uc(UC_ARCH_X86, UC_MODE_16)
        cpu.mem_map(0, 0x110000)
        cpu.mem_write(0xc0000, data[:0x10000].ljust(0x10000, b'\xff'))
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
        self.config[0x10:0x1c] = b''.join(value.to_bytes(4, 'little') for value in (0xe0000008, self.io | 1, 0xfc000000))
        self.config_address = 0
        # The first Radeon has 32 PLL registers. The bits above select a byte.
        self.pll_mask = 0x1f if data[pci + 6:pci + 8] in (b'DQ', b'EQ', b'FQ', b'GQ') else 0x3f
        self.registers: defaultdict[int, int] = defaultdict(int, {
            0xf8: 64 << 20, 0xf10: 0xe0000000, 0xf18: 0xfc000000})  # Startup replaces the memory size.
        self.pll: defaultdict[int, int] = defaultdict(int)
        self.controller: defaultdict[int, int] = defaultdict(int)
        self.memory: defaultdict[int, int] = defaultdict(int)
        self.vga: dict[tuple[int, int], int] = {}
        self.vga_index: dict[int, int] = {}
        self.attribute_data = False
        self.reads, self.timer, self.timer_high = 0, 0xffff, False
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
        if address == 0x5c:
            return self.reads * 9  # The position of the beam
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
                store(self.memory, index & 0x7fffffff)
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
            self.attribute_data = not self.attribute_data
        else:
            self.vga[port, 0] = value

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
            if not 0x10 <= at < 0x28:
                self.config[at:at + size] = (self.register('ecx') & (1 << 8 * size) - 1).to_bytes(size, 'little')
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

    def connect(self, monitor: int) -> None:
        """Mark a monitor as found and in use, as the BIOS does at startup."""
        self.registers[SCRATCH_4] = monitor << 24 | monitor << 16 | monitor  # Old cards use the third byte.
        self.registers[SCRATCH_5] = monitor << 24

    def vbe_modes(self) -> list[int]:
        self.cpu.mem_write(BUFFER * 16, b'VBE2'.ljust(512, b'\0'))
        if self.int10(0x4f00, es=BUFFER, di=0) != 0x4f:
            raise BiosError('it has no VBE')
        offset, segment = self.words(BUFFER * 16 + 14, 2)
        modes = self.words(segment * 16 + offset, 256)
        return modes[:modes.index(0xffff)] if 0xffff in modes else modes

    def mode_information(self, mode: int) -> bytes:
        self.cpu.mem_write(BUFFER * 16, bytes(256))
        self.int10(0x4f01, cx=mode, es=BUFFER, di=0)
        return bytes(self.cpu.mem_read(BUFFER * 16, 256))

    def state(self) -> tuple:
        """Return what the last call wrote, and the variables of the BIOS."""
        return tuple(self.log), bytes(self.cpu.mem_read(0x449, 0x60)), bytes(self.cpu.mem_read(0x4a8, 4))

    def timing(self) -> Timing:
        """Return the picture that the CRT controller makes."""
        horizontal, vertical = self.registers[H_TOTAL], self.registers[V_TOTAL]
        divider = self.pll[4 + (self.registers[CLOCK_INDEX] >> 8 & 3)]
        reference = self.pll[3] & 0x3ff or 1
        return Timing(((horizontal >> 16 & 0x1ff) + 1) * 8, (vertical >> 16 & 0xfff) + 1, ((horizontal & 0x3ff) + 1) * 8,
                      (vertical & 0xfff) + 1,
                      REFERENCE * (divider & 0x7ff) / reference / POST_DIVIDERS.get(divider >> 16 & 7, 1) / 100)


@dataclass(frozen=True)
class Timing:
    width: int
    height: int
    h_total: int
    v_total: int
    clock: float  # MHz

    @property
    def rate(self) -> float:
        return self.clock * 1e6 / self.h_total / self.v_total

    def __str__(self) -> str:
        return f'{self.width}x{self.height} at {self.rate:.2f} Hz, {self.clock:.2f} MHz'


@dataclass
class Report:
    """The result of a comparison. An image without problems behaves like the original, except for its new modes."""
    problems: list[str] = field(default_factory=list)
    passed: list[str] = field(default_factory=list)
    timings: dict[int, Timing] = field(default_factory=dict)  # Of the new modes


VGA_MODES = (0x03, 0x12, 0x13, 0x6a)


def _run(card: Card, action, *values, **registers) -> tuple:
    """Return the result and the effects of a call, or its error."""
    try:
        return action(*values, **registers), *card.state()
    except BiosError as error:
        return str(error),


def _panel(timing: Timing) -> bytes:
    """Return the EDID timing of a digital panel."""
    blank, lines = timing.h_total - timing.width, timing.v_total - timing.height
    return round(timing.clock * 100).to_bytes(2, 'little') + bytes((
        timing.width & 255, blank & 255, timing.width >> 8 << 4 | blank >> 8,
        timing.height & 255, lines & 255, timing.height >> 8 << 4 | lines >> 8,
        48, 32, 0x35, 0, 0, 0, 0, 0, 0, 0x1e))


def compare(old: bytes, new: bytes) -> Report:
    """Start both images, set every mode, and report each difference."""
    from .decompile import decompile
    report = Report()
    before, after = Card(old), Card(new)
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
        report.problems.append('Startup writes other register values')
    else:
        report.passed.append(f'Startup writes the same {len(before.log)} register values')
    if before.cpu.mem_read(0xb8000, 4000) != after.cpu.mem_read(0xb8000, 4000):
        report.problems.append('The startup message is different')

    for card in (before, after):
        card.connect(CRT)
    changed = [mode for mode in VGA_MODES if _run(before, before.int10, mode) != _run(after, after.int10, mode)]
    try:
        old_modes, new_modes = before.vbe_modes(), after.vbe_modes()
    except BiosError as error:
        report.problems.append(f'The list of VBE modes fails: {error}')
        return report
    if missing := [mode for mode in old_modes if mode not in new_modes]:
        report.problems.append('VBE modes are missing: ' + ', '.join(f'{mode:#x}' for mode in missing))
    common = [mode for mode in old_modes if mode in new_modes]
    failed, broken = [], 0
    for mode in common:
        results = []
        for card in (before, after):
            information = _run(card, card.mode_information, mode)
            results.append((information, _run(card, card.int10, 0x4f02, bx=_flags(mode, information[0])), _run(card, card.int10, 0x4f03),
                            card.register('bx'), card.timing()))
        if isinstance(results[0][1][0], str):
            failed.append(mode)
        if results[0] != results[1]:
            changed.append(mode)
        broken += isinstance(results[1][1][0], str) and not isinstance(results[0][1][0], str)
        if broken == 3:  # Each one takes long.
            report.problems.append('Several VBE modes crash or do not end. The test stopped')
            return report
    if changed:
        report.problems.append('These modes are different: ' + ', '.join(f'{mode:#x}' for mode in changed))
    else:
        report.passed.append(f'All {len(common)} old VBE modes and {len(VGA_MODES)} VGA modes write the same register values')

    if failed:
        report.problems.append('The emulator cannot check these modes, because they fail in both images: '
                               + ', '.join(f'{mode:#x}' for mode in failed))

    # Find the place for the timing of a digital panel. Some images have none.
    buffer = next((table['offset'] for table in decompile(new)['tables'] if table['name'] == 'panel_timing_buffer'), None)
    for mode in new_modes:
        if mode in old_modes:
            continue
        try:
            text = _check_new_mode(after, mode)
            report.timings[mode] = timing = after.timing()
            if buffer is not None:
                after.cpu.mem_write(0xc0000 + buffer, _panel(timing))
                after.connect(DVI)
                try:
                    _check_new_mode(after, mode)
                except BiosError as error:
                    raise BiosError(f'on a digital panel, {error}') from None
                finally:
                    after.connect(CRT)
                text += ', also on a digital panel of this size'
            report.passed.append(f'New VBE mode {mode:#x}: {text}')
        except BiosError as error:
            report.problems.append(f'New VBE mode {mode:#x}: {error}')
    return report


def _flags(mode: int, information: bytes | str, clear: bool = False) -> int:
    """Ask for a linear frame buffer if there is one."""
    linear = isinstance(information, bytes) and information[0] & 0x80
    return mode | (0x4000 if linear else 0) | (0 if clear else 0x8000)


def _check_new_mode(card: Card, mode: int) -> str:
    information = card.mode_information(mode)
    width, height, depth = *(int.from_bytes(information[at:at + 2], 'little') for at in (0x12, 0x14)), information[0x19]
    pitch = int.from_bytes(information[0x10:0x12], 'little')
    if not information[0] & 1:
        raise BiosError('the BIOS says that the card or the monitor does not support it')
    # Setting a mode normally clears the memory, with code that the comparison of the old modes skips.
    if (result := card.int10(0x4f02, bx=_flags(mode, information, clear=True))) != 0x4f:
        raise BiosError(f'the BIOS refuses it with {result:#06x}')
    timing = card.timing()
    if (timing.width, timing.height) != (width, height):
        raise BiosError(f'the picture is {timing.width}x{timing.height} instead of {width}x{height}')
    if pitch < width * ((depth + 7) // 8):
        raise BiosError(f'a line of {width} pixels does not fit into {pitch} bytes')
    card.int10(0x4f03)
    if (found := card.register('bx') & 0x1ff) != mode:
        raise BiosError(f'the BIOS then reports mode {found:#x}')
    return f'{timing}, {depth} bpp'
