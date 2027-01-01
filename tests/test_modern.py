"""Modern firmware decode boundaries and lossless imports."""
import copy
from pathlib import Path
import unittest

from radeation_cli import engine, modern
from radeation_cli.binary import BiosError, Image

ROOT = Path(__file__).resolve().parents[1]
NAMES = ('RXVega64.AMD.8192.170320', 'RX5700XT.Dicasver.8192.230213',
         'RX6700XT.Biostar.12288.210125', 'RX7700XT.XFX.12288.230801',
         'RX9070XT.PowerColor.16384.250813')


class ModernBiosTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.data = {name: (ROOT / 'bios' / (name+'.rom')).read_bytes() for name in NAMES}
        cls.docs = {name: engine.export_document(data) for name,data in cls.data.items()}

    def test_all_modern_sources_roundtrip_and_cover_exact_table_bytes(self) -> None:
        for name,doc in self.docs.items():
            with self.subTest(name=name):
                data=self.data[name]
                self.assertEqual(doc['format'],modern.SCHEMA)
                self.assertEqual(doc['read_only'],name in NAMES[3:])
                self.assertEqual(engine.import_document(doc),data)
                self.assertEqual(any(f['editable'] for f in doc['fields']),not doc['read_only'])
                self.assertTrue(all(f.get('description') for f in doc['fields']))
                for rom in doc['roms']:
                    for table in rom['tables']:
                        start,size=table['offset'],table['size']
                        self.assertEqual(bytes.fromhex(table['raw_hex']),data[start:start+size])
                    self.assertTrue(rom['decompiler']['available'])
                    self.assertGreater(rom['decompiler']['coverage']['lifted_instructions'],0)
                    for read in rom['decompiler']['rom_reads']:
                        self.assertEqual(read['offset'],read['rom_offset'])
                        self.assertEqual(read['rom_offset'],rom['offset']+read['relative_rom_offset'])
                        self.assertGreaterEqual(read['offset'],rom['offset'])
                        self.assertLessEqual(read['offset']+read['size'],rom['offset']+rom['size'])
                        self.assertEqual(read['source_sha256'],rom['sha256'])
                for field in doc['fields']:
                    self.assertLessEqual(field['offset']+field['size'],len(data))
                    for read in field.get('command_consumers',[]):
                        self.assertLess(read['read_offset'],field['offset']+field['size'])
                        self.assertLess(field['offset'],read['read_offset']+read['read_size'])

    def test_variable_length_memory_modules_decode_actual_sizes_and_part_numbers(self) -> None:
        for name,size,part in zip(NAMES[:3],(8192,8192,12288),('KHA843801B','K4Z80325BC','K4ZAF325BM')):
            fields=self.docs[name]['fields']
            self.assertEqual(next(f['value'] for f in fields if f['name']=='memory_size'),size)
            self.assertEqual(next(f['value'] for f in fields if f['name']=='dram_pnstring'),part)

    def test_value_metadata_source_and_save_mode_changes_rejected(self) -> None:
        name=NAMES[2]
        for operation in ('value','editable','source','missing'):
            doc=copy.deepcopy(self.docs[name])
            if operation=='value': doc['fields'][0]['value']+=1
            elif operation=='editable': doc['fields'][0]['editable']=True
            elif operation=='source': doc['source']['sha256']='0'*64
            else: doc['fields'].pop()
            with self.subTest(operation=operation),self.assertRaises(BiosError):
                engine.import_document(doc)
        with self.assertRaises(BiosError):
            engine.import_document(self.docs[name],save_mode='atombios')

    def test_unknown_table_revision_keeps_raw_without_assuming_field_layout(self) -> None:
        data=bytearray(self.data[NAMES[2]])
        table=Image(data).table('data',28)
        data[table['offset']+3]=99
        doc=engine.export_document(bytes(data))
        self.assertFalse(any(f['group'].startswith('VRAM_Info') for f in doc['fields']))
        self.assertTrue(any(t['name']=='VRAM_Info' and t['revision']==99 for t in doc['roms'][0]['tables']))

    def test_bad_module_length_and_truncated_firmware_table_rejected(self) -> None:
        for bad in ('module','firmware'):
            data=bytearray(self.data[NAMES[2]])
            image=Image(data)
            if bad=='module': offset=image.table('data',28)['offset']+24+10; data[offset:offset+2]=b'\x01\0'
            else: offset=image.table('data',4)['offset']; data[offset:offset+2]=b'\x40\0'
            with self.subTest(bad=bad),self.assertRaises(BiosError):
                engine.export_document(bytes(data))


if __name__=='__main__':
    unittest.main()
