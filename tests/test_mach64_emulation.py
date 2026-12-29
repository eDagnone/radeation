"""Runs the PLL setup of Rage BIOSes in an emulator and checks the registers that it programs."""
import unittest
from pathlib import Path

try:
    from unicorn import UC_ARCH_X86, UC_HOOK_INSN, UC_MODE_16, Uc
    from unicorn.x86_const import (UC_X86_INS_IN, UC_X86_INS_OUT, UC_X86_REG_CS, UC_X86_REG_DS, UC_X86_REG_IP,
                                   UC_X86_REG_SP, UC_X86_REG_SS)
except ModuleNotFoundError:
    raise unittest.SkipTest('Unicorn required')

from radeation_cli import engine
from radeation_cli.precombios import mach64

BIOS = Path(__file__).resolve().parents[1] / 'bios'
MCLK_FB_DIV, PLL_EXT_CNTL = 4, 11


def program_pll(data: bytes) -> dict[int, int]:
    """Run the power-on PLL setup. Return the PLL registers that it writes."""
    code = mach64.CLOCKS.search(data) or mach64.MOBILITY_CLOCK.search(data) or mach64.XL_SCRIPT_CLOCK.search(data)
    start = code.start('setup' if code.re is mach64.XL_SCRIPT_CLOCK else 0)
    cpu = Uc(UC_ARCH_X86, UC_MODE_16)
    cpu.mem_map(0, 0x100000)
    cpu.mem_write(0xc0000, data[:0x10000])
    for register, value in ((UC_X86_REG_CS, 0xc000), (UC_X86_REG_DS, 0xc000), (UC_X86_REG_SS, 0x1000),
                            (UC_X86_REG_SP, 0xff00)):
        cpu.reg_write(register, value)
    address, reads, registers = 0, 0, {}

    def read(_cpu, port, size, _) -> int:
        nonlocal reads
        reads += 1
        if port & 0xff == 0x92:
            return registers.get(address >> 2, 0)
        # The delay loops wait for a changing bit.
        return address if port & 0xff == 0x91 else (0x5555, 0xaaaa)[reads % 2] & (1 << 8 * size) - 1

    def write(_cpu, port, _size, value, _) -> None:
        nonlocal address
        if port & 0xff == 0x91:
            address = value & 0xff
        elif port & 0xff == 0x92 and address & 2:
            registers[address >> 2] = value & 0xff

    cpu.hook_add(UC_HOOK_INSN, read, None, 1, 0, UC_X86_INS_IN)
    cpu.hook_add(UC_HOOK_INSN, write, None, 1, 0, UC_X86_INS_OUT)
    cpu.emu_start(0xc0000 + start, 0xc0000 + code.end(), count=30_000_000)
    if cpu.reg_read(UC_X86_REG_IP) != code.end():
        raise AssertionError('The PLL setup did not finish')
    return registers


def edit_clock(data: bytes, clock: int) -> bytes:
    document = engine.export_document(data)
    for field in document['fields']:
        if field['path'] == 'boot.mclk':
            field['value'] = clock
    return engine.import_document(document)


class EmulationTests(unittest.TestCase):
    def test_bios_programs_the_predicted_dividers(self) -> None:
        for name in ('ragepro_agp_113-40212-103', 'ragepro_agp_113-49801-101_1998', 'ragepro_agp_113-49801-101_2000',
                     'ragepro_agp_turbo_3.091', 'ragepro_pci_113-41901-104', 'rage2c_agp_113-49302-100',
                     'rage2c_agp_113-52805-101', 'rage2c_agp_113-ev205-s00', 'rage2c_pci_113-61801-101'):
            data = (BIOS / f'video__mach64__{name}.bin').read_bytes()
            pll = mach64.memory_pll(engine.export_document(data))
            for divider, clock in ((2, 9000), (2, 11825), (1, 11826), (1, 12500), (1, 14318), (1, 23500)):
                with self.subTest(name, divider=divider, clock=clock):
                    document = engine.export_document(data)
                    values = {'boot.mclk': clock, 'boot.mclk_divider': divider - 1}
                    for field in document['fields']:
                        field['value'] = values.get(field['path'], field['value'])
                    registers = program_pll(engine.import_document(document))
                    self.assertEqual((registers[MCLK_FB_DIV], registers[PLL_EXT_CNTL]),
                                     (pll.feedback(clock, divider), divider - 1))
                    self.assertAlmostEqual(pll.clock(registers[MCLK_FB_DIV], divider), clock, delta=60)

    def test_rage_mobility_clock(self) -> None:
        for path in sorted(BIOS.glob('video__mach64__ragemobility_*')):
            data = path.read_bytes()
            for clock in (2952, 8000, 12500, 16600, 23598):
                registers = program_pll(edit_clock(data, clock))
                with self.subTest(path.name, clock=clock):
                    self.assertTrue(registers[PLL_EXT_CNTL] & 8)
                    # The PLL runs at reference * 4 * feedback / 64, and the memory at half of that.
                    self.assertAlmostEqual(2950 * 4 * registers[MCLK_FB_DIV] / 64 / 2, clock, delta=93)

    def test_rage_xl_clock(self) -> None:
        # The first BIOS has a table with the memory settings, the second one a script.
        for name in ('113-72301-101', '113-72307-100'):
            data = (BIOS / f'video__mach64__ragexl_pci_{name}.bin').read_bytes()
            for clock in (2952, 6300, 8300, 11825):
                registers = program_pll(edit_clock(data, clock))
                with self.subTest(name, clock=clock):
                    self.assertEqual(registers[PLL_EXT_CNTL], 10)
                    # The PLL runs at reference * 4 * feedback / 31, and the memory at a quarter of that.
                    self.assertAlmostEqual(1432 * registers[MCLK_FB_DIV] / 31, clock, delta=47)

    def test_standard_divider_cannot_reach_125_mhz(self) -> None:
        """Without the PLL change, the feedback divider of 270 overflows to 14 and the memory runs at 6.5 MHz."""
        data = bytearray((BIOS / 'video__mach64__ragepro_agp_113-49801-101_1998.bin').read_bytes())
        pll = mach64.memory_pll(engine.export_document(bytes(data)))
        self.assertEqual(pll.feedback(12500, 2), 270)
        offset = mach64.CLOCKS.search(data).start('mclk')
        data[offset:offset + 2] = (12500).to_bytes(2, 'little')
        feedback = program_pll(bytes(data))[MCLK_FB_DIV]
        self.assertEqual((feedback, round(pll.clock(feedback, 2))), (14, 647))


if __name__ == '__main__':
    unittest.main()
