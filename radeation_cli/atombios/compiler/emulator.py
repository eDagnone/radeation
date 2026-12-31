"""Run an ATOMBIOS image on a model of its card, and compare how two images behave.

It adds what these cards have to the model of a COMBIOS card: a flat space of registers, engines that answer after a while,
and a digital monitor on newer cards.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import replace
from functools import partial

try:
    from unicorn import UC_HOOK_MEM_READ
except ImportError:
    pass

from ...binary import BiosError, Image
from ...combios.compiler import emulator as combios
from ...combios.compiler.emulator import BEAM, CLOCK_INDEX, MM_DATA, MM_INDEX, Report, Timing
from ...rabit_integrity import _Rom, _rotate_checksum, stored_key
from ..disasm import disassemble_table

LEGACY = range(0x3000, 0x6000)  # Device IDs of the X700 and X800 series, which have the registers of older cards
WANTS_SIZE = *range(0x94c0, 0x94d0), *range(0x9580, 0x9590)  # The HD 2400 and 2600 only use wide modes if the monitor has them.
SIZES = {0x2120: 1920, 0x2124: 1440, 0x29c0: 1920, 0x29c4: 1440}  # Where they keep the sizes of two CRT monitors, in the last 16 KB
DAC_CONTROL = 0x58
AUX_STATUS = range(0x6210, 0x63f0, 0x50)
COUNTERS = 0x3f54, 0xc354, 0x3b108  # They always run.
PINS = 0x1a4, 0x17a4, 0x7e1c, 0xacc
PCI_MIRRORS = 0x40, 0x50  # Pages of registers with the PCI configuration
SMN_INDEX, SMN_DATA, SMN_PCI = 0x30, 0x34, 0x101400
STARTED = 0x14c  # The firmware of an RX 6000 card sets a bit here before it runs the BIOS.
PATIENCE = 40  # So many reads without a write mean that the BIOS waits for another value.
STEADY = 0x2e0, BEAM  # Except for these registers
SMC_INDEX, SMC_DATA = 0x208, 0x20c  # Registers of the clock and power controller since the R7 260X
CHECKSUM = 0xc0021
I2C_TABLE = 54  # The command table that talks to monitors
# The I2C engine, by its data register: the status register, its bits for success, and the registers that tell if a monitor is connected
I2C = {0x1f51: (0x1f4c, 1, (0x1f41, 0x1f45)), 0x1f5d: (0x1f4f, 4, (0x1f41, 0x1f45, 0x1f4a)),
       0x1f66: (0x1f62, 0x10, (0x1f40, 0x1f43, 0x1f46, 0x1f49, 0x1f70, 0x1f7d)), 0x183a: (0x1836, 0x10, range(0x1807, 0x1819, 3)),
       0x16fa: (0x16f6, 0x10, range(0x1898, 0x18c8, 8)), 0x4a6a: (0x4a66, 0x10, range(0x4ac0, 0x4af0, 8)),
       0x5372: (0x535b, 4, range(0x53d4, 0x5404, 8))}
WIRES = LEVEL, RELEASE, INPUT = 0x7e44, 0x7e48, 0x7e4c  # Pins that the BIOS of a CrossFire master uses as an I2C bus
DVI_CHIP, MONITOR = 0x50, 0xa0  # The devices on this bus
CHIP_OUTPUT = 0x7980  # The output of the graphics chip to the DVI chip
# The first display controller: the timing registers, and those of the picture in memory
H_TOTAL, H_BLANK, H_SYNC, H_POLARITY, V_TOTAL, V_BLANK, V_SYNC, V_POLARITY, GRAPHICS, PITCH = range(10)
AVIVO = 0x6000, 0x6004, 0x6008, 0x600c, 0x6020, 0x6024, 0x6028, 0x602c, 0x6104, 0x6120
EVERGREEN = 0x6e00, 0x6e04, 0x6e08, 0x6e0c, 0x6e1c, 0x6e34, 0x6e38, 0x6e3c, 0x6804, 0x6818
FILL_PITCH, FILL_SIZE = 0x1408, 0x143c  # The engine that clears the memory of the X series: bytes in a line, lines and pixels
CLEAR = {0x8608: 0x8604, 0x8610: 0x8608}  # On later cards, registers for commands that do it, and those with the address
DP_CLOCK = 0x500  # Its settings, and then the numerator and the denominator
DEPTHS = {0: 8, 1: 15, 0x101: 16, 2: 32}  # By the two fields of the format
PANEL_MODES = range(0x70, 0x75)  # Timings that the BIOS gets from the monitor
PANEL = Timing(1920, 1080, 2200, 1125, 148.5, 2008, 44, 1084, 5, '++')
SMALL_PANEL = Timing(1280, 1024, 1688, 1066, 108, 1328, 112, 1025, 3, '++')  # Every card can use it.


def makes_panel_modes(image: Image) -> bool:
    """Check if the BIOS makes modes with the native resolution of the monitor. The cards since the HD 7000 series do."""
    table = next((table for table in image.tables if table['name'] == 'VESA_ToInternalModeLUT'), None)
    return bool(table) and any(image.data[at] in PANEL_MODES for at in range(table['offset'] + 7, table['offset'] + table['size'], 4))


def _edid(panel: Timing) -> bytes:
    """Describe a digital monitor with one resolution of its own, and with most of the older modes."""
    sizes = [code for code, width, height in (('8180', 1280, 1024), ('a940', 1600, 1200), ('8140', 1280, 960), ('9040', 1400, 1050))
             if width <= panel.width and height <= panel.height]
    data = bytes.fromhex('00ffffffffffff00 0469 0000 00000000 0014 0103 80341d78 0a ee91a3544c99260f5054'
                         + ('ffff80' if panel.height >= 1024 else 'fffe00') + ''.join(sizes) + '0101' * (8 - len(sizes))) + combios._panel(panel)
    data = data.ljust(126, b'\0') + b'\0'
    return data + bytes([-sum(data) & 255])


def _i2c_engine(image: Image) -> int | None:
    """Return the data register of the engine that the BIOS uses to talk to monitors."""
    table = next((table for table in image.tables if (table['kind'], table['index']) == ('command', I2C_TABLE)), None)
    code = disassemble_table(image.data[table['offset']:table['offset'] + table['size']])['instructions'] if table else []
    used = {operand['value'] for instruction in code for operand in instruction['operands'] if operand['space'] == 'REG'}
    return next((register for register in I2C if register in used), None)


class Bus:
    """The I2C bus of a CrossFire master, with the chip that has the DVI output, and the monitor behind it."""

    def __init__(self, edid: bytes) -> None:
        self.memory = {DVI_CHIP: bytearray(256), MONITOR: bytearray(edid * 2)}
        self.clock = self.data = 1
        self.count: int | None = None  # Bits of the current byte, if there is a transfer
        self.value = self.device = self.position = 0
        self.state = 'device'  # What comes next: the device, a position in it, or data
        self.low = False  # A device pulls the data line down.

    def drive(self, clock: int, data: int) -> None:
        """Follow the levels of the BIOS."""
        before, self.clock, last, self.data = self.clock, clock, self.data, data
        if clock and before and data != last:  # The start or the end of a transfer
            self.count, self.state, self.low = None if data else 0, 'device', False
        elif self.count is None or clock == before:
            return
        elif clock:
            self.count, self.value = self.count + 1, self.value << 1 | data
        else:
            if self.count == 8 and self.state != 'read':
                self._receive(self.value & 255)
            elif self.count == 9:
                if self.state == 'read' and self.value & 1:
                    self.count = None  # The BIOS wants no more bytes.
                    return
                self.count, self.state = 0, 'read' if self.device & 1 else self.state
                if self.state == 'read':
                    self.sent = self.memory[self.device & 0xfe][self.position & 255]
                    self.position += 1
            self.low = self.count < 8 and not self.sent >> 7 - self.count & 1 if self.state == 'read' else self.count == 8

    def _receive(self, value: int) -> None:
        if self.state == 'device':
            self.device, self.state = value, 'position'
            if value & 0xfe not in self.memory:
                self.count = None
        elif self.state == 'position':
            self.position, self.state = value, 'data'
        else:
            self.memory[self.device][self.position & 255] = value
            self.position += 1


class Card(combios.Card):
    """`powered` is the level of the input pins, which is how some cards find out about their power cable. Without a panel,
    only the oldest cards and the CrossFire masters have a monitor. The others then accept the modes that every monitor can show.
    """

    def __init__(self, data: bytes, powered: bool = True, panel: Timing | None = None) -> None:
        super().__init__(data)
        # Some command tables look into a missing data table, and use the checksum in the ROM header, which changes with each edit.
        self.cpu.hook_add(UC_HOOK_MEM_READ, lambda cpu, *_: cpu.mem_write(CHECKSUM, b'\0'), None, CHECKSUM - 1, CHECKSUM)
        image = Image(data, strict=False)
        self.device, self.powered = int.from_bytes(self.config[2:4], 'little'), powered
        # An image that was read from memory after startup still has the I/O address of its card.
        address = int.from_bytes(data[image.header + 0x16:image.header + 0x18], 'little')
        self.io = address if not address & 0xff and 0x1000 <= address < 0xf000 else 0xe000
        self.config[0x18:0x28] = b''.join(value.to_bytes(4, 'little') for value in (0xfc000004, 0, self.io | 1, 0))
        self.registers.clear()
        self.registers[STARTED] = 0x200
        self.polls: Counter[int] = Counter()
        self.written: set[tuple[int, int]] = set()
        self.filled = 0  # Bytes at the start of the memory
        # The data register of the I2C engine, if a monitor is connected
        self.data, self.engine, self.position, self.sent = data, None, 0, 0
        self.panels: dict[Timing, Card] = {}
        if makes_panel_modes(image):
            panel = panel or PANEL
        firmware = next((table['offset'] for table in image.tables if table['name'] == 'FirmwareInfo'), 0)
        self.crystal = int.from_bytes(data[firmware + 82:firmware + 84], 'little')
        if panel:
            self.engine = _i2c_engine(image)
        self.edid = _edid(panel or SMALL_PANEL)
        self.bus: Bus | None = None

    # ---- Registers ----

    def read(self, address: int) -> int:
        if address == MM_DATA and self.device in WANTS_SIZE and (size := SIZES.get(self.registers[MM_INDEX] & 0x3fff)):
            return size << 16
        if address in (MM_INDEX, MM_DATA, CLOCK_INDEX, 0x14, 0x4c):
            return super().read(address)
        if self.bus and address in WIRES:
            levels = ~self.registers[RELEASE] | self.registers[LEVEL]
            return levels & (0x001 if self.bus.low else 0x101) if address == INPUT else self.registers[address]
        if self.engine:
            status, done, connected = I2C[self.engine]
            if address == 4 * self.engine:
                self.position += 1
                return self.edid[(self.position - 1) % len(self.edid)] * 0x101
            if address == 4 * status:
                return done
            if address // 4 in connected:
                return self.registers[address] | 2
        value = self._value(address)
        self.polls[address] += 1
        if (count := self.polls[address]) > PATIENCE and address not in STEADY:
            return (value, 0xffffffff, 0, count * 0x01010101 & 0xffffffff, ~value & 0xffffffff)[count % 5]
        return value

    def _value(self, address: int) -> int:
        if self.device in LEGACY:  # A CRT is connected.
            return super().read(address) | (0x70 if address == DAC_CONTROL else 0)
        if address >> 8 in PCI_MIRRORS or address == SMN_DATA and self.registers[SMN_INDEX] >> 8 == SMN_PCI:
            at = (self.registers[SMN_INDEX] if address == SMN_DATA else address) & 0xfc
            return int.from_bytes(self.config[at:at + 4], 'little')
        if address == SMC_DATA:
            return self.controller[self.registers[SMC_INDEX]]
        if address == combios.GUI_STATUS:
            return 0x140  # Idle, with a free FIFO
        if address in AUX_STATUS:
            return 0x81  # No DisplayPort monitor answers.
        if address in COUNTERS:
            return self.reads << 24 & 0xffffffff
        return (0xffffffff if self.powered else 0) if address in PINS else self.registers[address]

    def write(self, address: int, value: int, mask: int) -> None:
        if address not in (MM_INDEX, MM_DATA) and (address, value) not in self.written:  # A new value can end a wait.
            if len(self.written) > 30:
                self.written.clear()
            self.written.add((address, value))
            self.polls.clear()
        if self.engine and address == 4 * self.engine:  # After its address, the monitor gets the place to read from.
            if value >> 16 == 1 or self.sent == 0xa0:
                self.position = value >> 8 & 255 if value >> 16 else value & 255
            self.sent = value
        if address == FILL_SIZE:
            self.filled = self.registers[FILL_PITCH] * (value >> 16)
        elif address in CLEAR and value >> 28 == 0xd and self.registers[CLEAR[address]] == self.filled:
            self.filled += value & 0x1fffff
        if self.device in LEGACY or address in (MM_INDEX, MM_DATA):
            super().write(address, value, mask)
        else:
            self.registers[address] = self.registers[address] & ~mask | value & mask
            self.log.append(('mmio', address, self.registers[address]))
            if address == SMC_DATA:
                self.controller[self.registers[SMC_INDEX]] = self.registers[address]
            if address == RELEASE or self.bus and address == LEVEL:
                self.bus = self.bus or Bus(self.edid)
                levels = ~self.registers[RELEASE] | self.registers[LEVEL]
                self.bus.drive(levels & 1, levels >> 8 & 1)

    def _in(self, cpu, port: int, size: int, data) -> int:
        # The BIOS can find its I/O address through a VGA port.
        return self.io >> 8 if port == 0x3c3 and size == 1 else super()._in(cpu, port, size, data)

    # ---- What the BIOS did ----

    def spoil(self) -> None:
        super().spoil()
        self.filled = 0

    def cleared(self, size: int) -> bool:
        return self.filled >= size or super().cleared(size)

    @staticmethod
    def intact(old: bytes, new: bytes) -> bool:
        rom = _Rom(new)
        image = bytearray(new[:rom.size])
        image[0x21], image[rom.crc:rom.crc + 4] = 0, bytes(4)
        return new[rom.crc:rom.crc + 4] == _rotate_checksum(image).to_bytes(4, 'little') and bool(stored_key(new) or not stored_key(old))

    def connect(self, monitor: int) -> None:
        """The BIOS looks for a monitor before each mode, so there is nothing to do."""

    def panel_only(self, mode: int) -> Timing | None:
        """A CrossFire master refuses what its monitor cannot show. The timing for another monitor comes from the tables."""
        if not self.master:
            return None
        lut, rows = ({table['name']: table['offset'] + 4 for table in Image(self.data, strict=False).tables if table['kind'] == 'data'}[name]
                     for name in ('VESA_ToInternalModeLUT', 'StandardVESA_Timing'))
        number = next(self.data[at + 3] for at in range(lut, 0x10000, 4) if self.data[at:at + 2] == mode.to_bytes(2, 'little'))
        row = next(at for at in range(rows, 0x10000, 32) if self.data[at + 30] == number)
        h_total, width, h_start, h_width, v_total, height, v_start, v_width, clock, flags = (
            int.from_bytes(self.data[at:at + 2], 'little') for at in range(row, row + 20, 2))
        return Timing(width, height, h_total, v_total, clock / 100, h_start, h_width, v_start, v_width,
                      ''.join('-' if flags & bit else '+' for bit in (2, 4)))

    def panel(self, timing: Timing) -> Card | None:
        """The BIOS can ask the monitor at startup only, so this starts another card."""
        if timing not in self.panels:
            self.panels[timing] = card = Card(self.data, self.powered, timing)
            try:
                card.start()
                if not any(card.mode_information(mode)[0] & 1 for mode in card.vbe_modes()[:4]):
                    card.engine = None
            except BiosError:
                card.engine = None  # The BIOS cannot use this simulated monitor at all.
        return self.panels[timing] if self.panels[timing].engine or self.panels[timing].master else None

    @property
    def master(self) -> bool:
        """Check if this is a CrossFire master. Its DVI chip gets each pixel in two halves."""
        return bool(self.bus and self.registers[CHIP_OUTPUT] & 1)

    def _display(self) -> list[int]:
        addresses = AVIVO if self.registers[AVIVO[H_TOTAL]] else EVERGREEN
        if not self.registers[addresses[H_TOTAL]]:
            raise BiosError('the emulator does not know the display registers of this card')
        return [self.registers[address] for address in addresses]

    def scanout(self) -> tuple[int, int | None]:
        if self.device in LEGACY:
            return super().scanout()
        display = self._display()
        return display[PITCH] & 0x3fff, DEPTHS.get(display[GRAPHICS] & 0x703)

    def timing(self) -> Timing:
        if self.device in LEGACY:  # The BIOS starts each sync pulse 8 pixels and a line later than its table says.
            timing = super().timing()
            return replace(timing, h_sync_start=timing.h_sync_start - 8, v_sync_start=timing.v_sync_start - 1)
        display = self._display()
        sizes = []
        for total, blank in ((display[H_TOTAL], display[H_BLANK]), (display[V_TOTAL], display[V_BLANK])):
            # The controller counts from the start of the sync pulse.
            total, start, end = total + 1, blank & 0xffff, blank >> 16
            sizes.append((start - end, total, total - end))
        (width, h_total, h_sync), (height, v_total, v_sync) = sizes
        return Timing(width, height, h_total, v_total, self._clock(), h_sync, display[H_SYNC] >> 16, v_sync, display[V_SYNC] >> 16,
                      ''.join('-' if display[at] & 1 else '+' for at in (H_POLARITY, V_POLARITY)))

    def _clock(self) -> float:
        """Return the frequency of the first pixel clock in MHz."""
        registers = self.registers
        if registers[AVIVO[H_TOTAL]]:
            reference, feedback, post = registers[0x404] & 0x3ff, (registers[0x430] >> 16) + (registers[0x430] & 15) / 10, registers[0x43c]
        elif registers[DP_CLOCK] & 2:  # DisplayPort makes the pixel clock from another one of 600 MHz.
            return 600 * registers[DP_CLOCK + 4] / (registers[DP_CLOCK + 8] or 1)
        else:
            feedback = (registers[0x404] >> 16 & 0x7ff) - (registers[0x404] & 15) / 10 - (registers[0x418] & 0xffff) / 0xa0000
            reference, post = registers[0x400] & 0x3ff, registers[0x408]
        return self.crystal / 100 * feedback / (reference or 1) / (post & 0x7f or 1) / (2 if self.master else 1)


def compare(old: bytes, new: bytes) -> Report:
    """Start both images, set every mode, and report each difference."""
    Image(old, strict=False)  # It raises an error for another kind of file.
    powered = True
    if combios.Uc is not None:
        try:
            Card(old).start()
        except BiosError:
            powered = False
    return combios.compare_cards(old, new, partial(Card, powered=powered))
