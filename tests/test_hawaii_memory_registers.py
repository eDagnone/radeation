import json
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
PROFILE = ROOT / 'radeation_cli/hawaii_memory_registers.json'


class HawaiiMemoryRegistersTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.profile = json.loads(PROFILE.read_text())

    def test_profile_identity_and_address_units(self) -> None:
        self.assertEqual(self.profile['schema'], 'atombios-register-profile-v1')
        self.assertEqual(self.profile['chip'], 'hawaii')
        self.assertEqual(self.profile['pci_vendor_id'], 0x1002)
        self.assertEqual(self.profile['pci_device_ids'], [0x67b0])
        self.assertEqual(self.profile['domain_address_units'],
                         {'MMIO': 'dword index', 'MC_SEQ': 'IO debug selector'})
        self.assertIn('Copyright (C) 2014', self.profile['license'])
        self.assertIn('Permission is hereby granted', self.profile['license'])

    def test_direct_memory_register_names_and_fields(self) -> None:
        mmio = self.profile['registers']['MMIO']
        self.assertEqual(mmio[str(0xab7)]['name'], 'MC_SEQ_IO_RESERVE_D0')
        self.assertEqual(mmio[str(0xa2f)]['name'], 'MC_SEQ_WR_CTL_D0')
        fields = {field['name']: field for field in mmio[str(0xa2f)]['fields']}
        self.assertEqual(fields['DQS_DLY'], {'name': 'DQS_DLY', 'mask': 0xf0, 'shift': 4})
        self.assertEqual(fields['ODT_EXT'], {'name': 'ODT_EXT', 'mask': 0x10000000, 'shift': 28})
        self.assertNotIn(str(0xab7 << 2), mmio)

    def test_io_debug_selectors_do_not_merge_tsm_or_mmio_names(self) -> None:
        self.assertEqual(self.profile['indirect_pairs'],
                         [{'index': 0xa91, 'data': 0xa92, 'domain': 'MC_SEQ'}])
        mmio = self.profile['registers']['MMIO']
        indexed = self.profile['registers']['MC_SEQ']
        self.assertEqual(mmio[str(0xa91)]['name'], 'MC_SEQ_IO_DEBUG_INDEX')
        self.assertEqual(mmio[str(0xa92)]['name'], 'MC_SEQ_IO_DEBUG_DATA')
        self.assertEqual(indexed['0']['name'], 'MC_IO_DEBUG_UP_0')
        self.assertEqual(indexed['3']['name'], 'MC_IO_DEBUG_UP_3')
        self.assertEqual(indexed[str(0x12c)]['name'], 'MC_IO_DEBUG_ADDRL_TXPHASE_D0')
        self.assertNotIn('0', mmio)
        self.assertNotIn(str(0x1ff), indexed)
        self.assertNotIn(str(0xab7), indexed)
        for address, register in indexed.items():
            self.assertLessEqual(int(address), 0x1ff)
            self.assertTrue(all(name.startswith('MC_IO_DEBUG_') for name in register['aliases']))

    def test_all_fields_fit_a_dword_and_preserve_named_aliases(self) -> None:
        for registers in self.profile['registers'].values():
            for register in registers.values():
                self.assertIn(register['name'], register['aliases'])
                for field in register['fields']:
                    self.assertGreater(field['mask'], 0)
                    self.assertLessEqual(field['mask'], 0xffffffff)
                    self.assertLess(field['shift'], 32)
                    self.assertEqual(field['mask'] & ((1 << field['shift']) - 1), 0)



if __name__ == '__main__':
    unittest.main()
