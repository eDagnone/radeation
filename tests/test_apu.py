"""BIOSes of APUs, whose PowerPlay table the system BIOS can fill in at startup."""
from pathlib import Path
import unittest

from radeation_cli import engine
from radeation_cli.binary import Image

BIOS = Path(__file__).resolve().parents[1] / 'bios'
LLANO = BIOS / 'Radeon HD 6520G (9647)__kernel-bug-attachment-71362.rom'
CEZANNE = BIOS / 'Radeon Vega Series (1638)__CezanneGenericVbios.rom'


class ApuTests(unittest.TestCase):
    @unittest.skipUnless(LLANO.exists(), 'Llano ROM fixture absent')
    def test_powerplay_clocks(self) -> None:
        data = LLANO.read_bytes()
        document = engine.export_document(data)
        self.assertEqual(engine.import_document(document), data)
        clocks = [record['fields'] for record in document['powerplay']['sections']['clocks']['records']]
        # The HD 6520G runs at 400 MHz.
        self.assertEqual([(clock['EngineClock']['value'], clock['VDDCIndex']['value']) for clock in clocks],
                         [(40000, 1), (27587, 0), (20000, 0)])
        clocks[0]['EngineClock']['value'] = 44400
        output = engine.import_document(document)
        self.assertEqual(sum(output[:output[2] * 512]) & 255, 0)
        changed = engine.export_document(output)['powerplay']['sections']['clocks']['records'][0]['fields']
        self.assertEqual(changed['EngineClock']['value'], 44400)

    @unittest.skipUnless(LLANO.exists(), 'Llano ROM fixture absent')
    def test_empty_powerplay_table(self) -> None:
        data = bytearray(LLANO.read_bytes())
        table = Image(data).table('data', 15)
        data[table['offset'] + 4:table['offset'] + table['size']] = bytes(table['size'] - 4)
        document = engine.export_document(bytes(data))
        self.assertNotIn('powerplay', document)
        self.assertEqual(engine.import_document(document), bytes(data))

    @unittest.skipUnless(CEZANNE.exists(), 'Cezanne ROM fixture absent')
    def test_one_invalid_table_leaves_the_others(self) -> None:
        data = CEZANNE.read_bytes()
        self.assertEqual([table['index'] for table in Image(data, strict=False).invalid_tables], [15])
        document = engine.export_document(data)
        self.assertEqual(engine.import_document(document), data)
        self.assertIn('roms/0/FirmwareInfo/bootup_sclk', {field['path'] for field in document['fields']})


if __name__ == '__main__':
    unittest.main()
