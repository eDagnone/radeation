"""Runs BIOSes of ATI cards from before the Rage in an emulator and checks the registers that edits change."""
import unittest
from collections import defaultdict

try:
    from unicorn import UC_ARCH_X86, UC_HOOK_CODE, UC_HOOK_INSN, UC_HOOK_INTR, UC_MODE_16, Uc
    from unicorn.x86_const import (UC_X86_INS_IN, UC_X86_INS_OUT, UC_X86_REG_AX, UC_X86_REG_BX, UC_X86_REG_CH, UC_X86_REG_CS,
                                   UC_X86_REG_DS, UC_X86_REG_EFLAGS, UC_X86_REG_IP, UC_X86_REG_SP, UC_X86_REG_SS)
except ModuleNotFoundError:
    raise unittest.SkipTest('Unicorn required')

from radeation_cli import engine
from tests.test_early import EGA, GX, HALVES, MACH32, WONDER, edit, load, mode, values

INDEXED = 0x3c4, 0x3ce, 0x3b4, 0x3d4, 0x1ce  # Index ports whose data port follows them
CRTC, ATI = 0x3d4, 0x1ce
STOP = 0x10  # Offset in segment 0xF000 where calls return


class Card:
    """A PC with one VGA card. Ports without a function return the last value written to them."""

    def __init__(self, data: bytes, ports: dict[int, int] | None = None, clock_chip: int | None = None,
                 pll_port: int | None = None) -> None:
        """Run the power-on code. clock_chip is the offset of the routine that loads the frequency in BX into entry CH of the clock chip."""
        self.cpu, self.fixed = Uc(UC_ARCH_X86, UC_MODE_16), ports or {}
        self.clocks, self.pll, self.pll_port = {}, defaultdict(int), pll_port
        self.ports, self.registers = defaultdict(int), defaultdict(int)
        self.reads, self.palette = 0, [0, 0, 0]
        self.cpu.mem_map(0, 0x110000)
        self.cpu.mem_write(0xc0000, data[:0x10000])
        self.cpu.mem_write(0xf0000, b'\xcf' * 0x10000)  # IRET
        self.cpu.mem_write(0, (0xf0000000).to_bytes(4, 'little') * 256)
        self.cpu.mem_write(0x410, b'\x21\0')
        self.cpu.mem_write(0x463, b'\xd4\x03')
        self.cpu.hook_add(UC_HOOK_INSN, self.read, None, 1, 0, UC_X86_INS_IN)
        self.cpu.hook_add(UC_HOOK_INSN, self.write, None, 1, 0, UC_X86_INS_OUT)
        self.cpu.hook_add(UC_HOOK_INTR, self.interrupt)
        if clock_chip is not None:
            self.cpu.hook_add(UC_HOOK_CODE, self.load_clock, None, 0xc0000 + clock_chip, 0xc0000 + clock_chip)
        self.call(0xc000, 3)

    def load_clock(self, cpu, *_) -> None:
        self.clocks[cpu.reg_read(UC_X86_REG_CH) & 0x1f] = cpu.reg_read(UC_X86_REG_BX)

    def word(self, address: int) -> int:
        return int.from_bytes(self.cpu.mem_read(address, 2), 'little')

    def push(self, *words: int) -> None:
        for word in words:
            stack = self.cpu.reg_read(UC_X86_REG_SP) - 2 & 0xffff
            self.cpu.reg_write(UC_X86_REG_SP, stack)
            self.cpu.mem_write((self.cpu.reg_read(UC_X86_REG_SS) << 4) + stack, (word & 0xffff).to_bytes(2, 'little'))

    def interrupt(self, cpu, number, _) -> None:
        self.push(*(cpu.reg_read(register) for register in (UC_X86_REG_EFLAGS, UC_X86_REG_CS, UC_X86_REG_IP)))
        cpu.reg_write(UC_X86_REG_CS, self.word(number * 4 + 2))
        cpu.reg_write(UC_X86_REG_IP, self.word(number * 4))

    def byte(self, port: int) -> int:
        self.reads += 1
        if port in self.fixed:
            return self.fixed[port]
        if self.pll_port and port == self.pll_port + 1:
            return self.pll[self.ports[self.pll_port] >> 2]
        if port in (0x3ba, 0x3da):  # Retrace status
            return (0, 9, 1, 8, 0xff)[self.reads % 5]
        if port == 0x3cd:  # Extended registers of the EGA Wonder, with their index in port 0x3cb
            return self.registers[0x3cb, self.ports[0x3cb]]
        if port in (*range(0x40, 0x44), 0x61):  # Timer
            return self.reads * 37 & 255
        if port == 0x3c2:  # The comparator finds a color monitor.
            return 0x10 if max(self.palette) < 0x13 else 0
        if port == 0x3cc:
            return self.ports[0x3c2]
        return self.registers[port - 1, self.ports[port - 1]] if port - 1 in INDEXED else self.ports[port]

    def read(self, _cpu, port, size, _) -> int:
        return sum(self.byte(port + at) << 8 * at for at in range(size))

    def write(self, _cpu, port, size, value, _) -> None:
        for at in range(size):
            byte = value >> 8 * at & 255
            if port + at - 1 in INDEXED:
                self.registers[port + at - 1, self.ports[port + at - 1]] = byte
            if self.pll_port and port + at == self.pll_port + 1 and self.ports[self.pll_port] & 2:
                self.pll[self.ports[self.pll_port] >> 2] = byte
            if port + at == 0x3cd:
                self.registers[0x3cb, self.ports[0x3cb]] = byte
            if port + at == 0x3c9:
                self.palette = self.palette[1:] + [byte]
            self.ports[port + at] = byte

    def call(self, segment: int, offset: int, ax: int = 0) -> None:
        for register, value in ((UC_X86_REG_SS, 0x7000), (UC_X86_REG_SP, 0xfff0), (UC_X86_REG_DS, 0x40),
                                (UC_X86_REG_AX, ax), (UC_X86_REG_CS, segment)):
            self.cpu.reg_write(register, value)
        self.push(0x202, 0xf000, STOP)
        self.cpu.emu_start((segment << 4) + offset, 0xf0000 + STOP, count=60_000_000)
        if (self.cpu.reg_read(UC_X86_REG_CS), self.cpu.reg_read(UC_X86_REG_IP)) != (0xf000, STOP):
            raise AssertionError('The BIOS did not return')

    def set_mode(self, number: int) -> None:
        self.call(self.word(0x42), self.word(0x40), number)


class Mach64Tests(unittest.TestCase):
    def test_gx_clocks(self) -> None:
        for name in ('video__mach64__bios.bin', GX, 'video__mach64__mach64_vlb_vram.bin',
                     'video__mach64__xpression_vlb_113-27802-101.bin', 'video__mach64__xpression_vlb_113-27804-101.bin'):
            with self.subTest(name):
                data = load(name)
                found = values(data)
                sources = {path: clock + 50 for path, clock in found.items() if path.startswith('pll.source.')}
                self.assertEqual(len(sources), 14)
                memory = [path for path in found if path.startswith('boot.mclk')]
                output = edit(data, sources | dict(zip(memory, (4400, 4500))))
                clocks = Card(output, clock_chip=output.index(b'\x53\x9c\xfa\xba\xec\x4a') - 3).clocks
                self.assertEqual({path: clocks[int(path.rsplit('.', 1)[1])] for path in sources}, sources)
                self.assertIn(clocks[0x13], (4400, 4500))  # Entry 0x13 drives the memory.

    def test_gx_memory_timings(self) -> None:
        data = load('video__mach64__xpression_vlb_113-27804-101.bin')
        before = Card(data).ports[0x52ed]
        after = Card(edit(data, {'memory.timings.trc': 0, 'memory.timings.full_pulse': 0})).ports[0x52ed]
        self.assertEqual((before & 7, after & 7), (3, 0))

    def test_ct_clocks_and_timings(self) -> None:
        # Name, ports of the PLL address and data and of the second byte of MEM_CNTL, and the chip ID that the BIOS reads
        for name, address, memory, ports in (
                ('ATI Mach64 (PCI) (113-32103-102) (1995-08-03) (MX27C512).bin', 0x4aed, 0x52ed, {}),
                ('video__mach64__mach64-68b110b8cddfd546595673.bin', 0xe091, 0xe0b1, {0xe0e0: 0x54, 0xe0e1: 0x43, 0xe0e2: 0, 0xe0e3: 0})):
            data = load(name)
            for clock in (4074, 6000, 8146):
                with self.subTest(name, clock=clock):
                    output = edit(data, {'boot.mclk': clock, 'pll.source.0': 3000, 'memory.timings.trc': 1, 'memory.timings.trefi': 3})
                    # Both copies of the BIOS change.
                    self.assertEqual(output[:0x8000], output[0x8000:])
                    card = Card(output, ports, pll_port=address)
                    pll = card.pll
                    # The memory clock and the first pixel clock are reference * 2 * feedback / (45 * output divider).
                    divider = 1 << (pll[3] >> 4 & 3)
                    self.assertAlmostEqual(2 * 1432 * pll[4] / 45 / divider, clock, delta=64)
                    self.assertAlmostEqual(2 * 1432 * pll[7] / 45 / (1 << (pll[6] & 3)), 3000, delta=64)
                    self.assertEqual(card.ports[memory] >> 1 & 15, 1 | 3 << 2)


class Mach32Tests(unittest.TestCase):
    def test_memory_timings(self) -> None:
        """The BIOS reads the memory type from CONFIG_STATUS_1 and programs the timings of this type."""
        for name in (MACH32, HALVES[0], 'ATI Mach32 (VLB) (113-19509-102) (1993-08-27) (27256).bin'):
            data = load(name)
            for memory in range(4):
                with self.subTest(name, memory=memory):
                    prefix = f'memory.sets.{memory}.timings.'
                    changes = {'trc': 1, 'tcp': 1, 'read_delay': 2, 'read_latch': 0, 'read_latch_delay': 0, 'full_pulse': 1}
                    output = edit(data, {prefix + key: value for key, value in changes.items()})
                    ports = {0x12ee: memory << 4, 0x12ef: 0}
                    card = Card(output, ports)
                    self.assertEqual((card.ports[0x32ee] & 7, card.ports[0x32ef] >> 2 & 3), (5, 2))
                    self.assertEqual(card.ports[0x36ef] >> 4 & 7, 4)
                    other = Card(edit(data, {f'memory.sets.{(memory + 1) % 4}.timings.trc': 1}), ports)
                    self.assertEqual(other.ports[0x32ee], Card(data, ports).ports[0x32ee])


class ModeTests(unittest.TestCase):
    def test_timings_reach_the_crt_controller(self) -> None:
        for name in (GX, MACH32, HALVES[0], 'video__mach32__MACH32PCI.BIN', WONDER, 'video__ati18800__VGA_Wonder_V3-1.02.bin'):
            with self.subTest(name):
                data = load(name)
                prefix = mode(data, '12')
                card = Card(edit(data, {prefix + 'h_total': 816, prefix + 'v_total': 530, prefix + 'h_sync_start': 664,
                                        prefix + 'v_sync_start': 492, prefix + 'vsync_polarity': 0}))
                card.set_mode(0x12)
                crtc = [card.registers[CRTC, index] for index in range(0x12)]
                self.assertEqual((crtc[0] + 5) * 8, 816)
                self.assertEqual(crtc[4] * 8, 664)
                self.assertEqual((crtc[6] | (crtc[7] & 1) << 8 | (crtc[7] >> 5 & 1) << 9) + 2, 530)
                self.assertEqual(crtc[0x10] | (crtc[7] >> 2 & 1) << 8 | (crtc[7] >> 7) << 9, 492)
                self.assertEqual(card.ports[0x3c2] >> 6, 1)

    def test_ega_modes_use_their_records(self) -> None:
        """Edited records reach the sequencer, the Misc output and the CRT controller, except cursor and address."""
        later = {0x00: 0, 0x03: 2, 0x04: 4, 0x06: 6, 0x07: 7, 0x0d: 10, 0x0e: 11, 0x0f: 14, 0x10: 15, 0x23: 31, 0x51: 72, 0x52: 73}
        vip = {0x00: 20, 0x03: 21, 0x04: 4, 0x06: 6, 0x0d: 10, 0x0e: 11, 0x10: 13, 0x11: 23, 0x12: 24}
        for name, numbers in zip(EGA, ({0: 0}, {0: 0}, later, later, vip)):
            document = engine.export_document(load(name))
            output = edit(load(name), {field['path']: field['value'] + field.get('divisor', 1) for field in document['fields']
                                       if field['path'].endswith('.v_total') and field['value'] < field['maximum']})
            card = Card(output, {0x3c2: 0x10})
            for number, index in numbers.items():
                with self.subTest(name, mode=hex(number)):
                    at = document['bios']['modes']['records'][index]['offset']
                    record = output[at:at + 64]
                    card.set_mode(number)
                    port = CRTC if record[9] & 1 else 0x3b4
                    self.assertEqual([card.registers[0x3c4, at] for at in (1, 2)], [value & 0x7f for value in record[5:7]])
                    self.assertEqual(card.ports[0x3c2] & 0xe3, record[9] & 0xe3)
                    self.assertEqual([card.registers[port, at] for at in range(0x19) if not 0xa <= at < 0x10],
                                     [record[10 + at] for at in range(0x19) if not 0xa <= at < 0x10])

    def test_ega_clock_selection(self) -> None:
        for name, number, index in ((EGA[2], 0x10, 15), (EGA[3], 0x10, 15), (EGA[4], 0x12, 24)):
            data = load(name)
            path = f'display.modes.{index}.clock_select'
            field = next(field for field in engine.export_document(data)['fields'] if field['path'] == path)
            for choice in field['choices']:
                with self.subTest(name, clock=choice['label']):
                    card = Card(edit(data, {path: choice['value']}), {0x3c2: 0x10})
                    card.set_mode(number)
                    divider = 2 if card.registers[0x3cb, 0xb] & 2 else 3
                    clock = (5664 / divider if card.registers[0x3cb, 1] & 0x80 else
                             (1432, 3251 if card.registers[0x3cb, 3] & 0x10 else 1626, 2518)[card.ports[0x3c2] >> 2 & 3])
                    self.assertEqual(choice['clock'], round(clock))

    def test_clock_selection(self) -> None:
        """Each choice sets the bits that select the clock source and the divider."""
        for name, inverted in ((GX, 0), (MACH32, 0), (WONDER, 1), ('video__ati18800__vgaedge16.vbi', 1)):
            data = load(name)
            prefix = mode(data, '12')
            field = next(field for field in engine.export_document(data)['fields'] if field['path'] == prefix + 'clock_select')
            for choice in field['choices']:
                if choice['clock'] < 2400:
                    continue  # Below 30 kHz
                with self.subTest(name, clock=choice['label']):
                    card = Card(edit(data, {prefix + 'clock_select': choice['value']}))
                    card.set_mode(0x12)
                    source = (card.ports[0x3c2] >> 2 & 3 | (card.registers[ATI, 0xb9] >> 1 & 1) << 2
                              | (card.registers[ATI, 0xbe] >> 4 & 1 ^ inverted) << 3)
                    self.assertEqual(source << 2 | card.registers[ATI, 0xb8] >> 6, choice['value'])


if __name__ == '__main__':
    unittest.main()
