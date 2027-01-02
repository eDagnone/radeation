"""Full-image preservation and importer boundaries on actual GCN ROMs."""
import copy
from pathlib import Path
import unittest

from radeation_cli import engine, gcn, modern
from radeation_cli.binary import BiosError

ROOT = Path(__file__).resolve().parents[1]
ROMS = sorted((ROOT / 'bios' / name for name in ('HD7770.Asus.2048.130410.rom', 'R7260X.Asus.2048.140611.rom', 'R9290X.Asus.4096.140805.rom', 'R9285.Gigabyte.2048.F4.rom', 'HD7870.Sapphire.2048.original.rom'))) + sorted((ROOT / 'bios' / name for name in ('R9380X.Asus.4096.151105.rom', 'RX580.Asus.8192.170328.rom', 'RX480.MSI.8192.161128_1.rom', 'R9280X.Sapphire.3072.140727.rom', 'HD7970.XFX.3072.120715.rom')))


class FullBiosTests(unittest.TestCase):

    def test_all_images_roundtrip_and_combined_edits_preserve_unrelated_bytes(self) -> None:
        self.assertEqual(len(ROMS), 10)
        for rom in ROMS:
            with self.subTest(rom=rom.name):
                data = rom.read_bytes()
                document = engine.export_document(data)
                self.assertEqual(document['format'], gcn.SCHEMA)
                self.assertEqual(engine.import_document(document), data)
                field = next(f for f in document['fields'] if f['path'] == 'firmware/DefaultEngineClock')
                field['value'] += 1
                pp = document['powerplay']['sections']['fan']['records'][0]['fields']['TMin']
                pp['value'] += 1
                output = engine.import_document(document)
                self.assertEqual(len(output), len(data))
                pp_offset = document['powerplay']['source']['table_offset'] + pp['offset']
                allowed = {0x21, *range(field['offset'], field['offset'] + field['size']),
                           *range(pp_offset, pp_offset + pp['bits'] // 8)}
                self.assertTrue(all(i in allowed for i, (a, b) in enumerate(zip(data, output)) if a != b))
                first_size = document['pci_images'][0]['size']
                self.assertEqual(sum(output[:first_size]) % 256, 0)
                self.assertEqual(data[first_size:], output[first_size:])
                reopened = engine.export_document(output)
                actual = next(f for f in reopened['fields'] if f['path'] == field['path'])
                self.assertEqual(actual['value'], field['value'])

    def test_dump_without_its_uefi_image_opens(self) -> None:
        for name in ('R9290X.Asus.4096.140805.rom', 'RX6700XT.Biostar.12288.210125.rom'):
            with self.subTest(name):
                data = (ROOT / 'bios' / name).read_bytes()
                if instances := modern._instances(data):
                    data = data[instances[0][0]:]
                complete = engine.export_document(data)
                data = data[:gcn.pci_images(data)[0]['size']]
                document = engine.export_document(data)
                self.assertEqual([field['path'] for field in document['fields']],
                                 [field['path'] for field in complete['fields']])
                self.assertEqual(engine.import_document(document), data)

    def test_metadata_readonly_overflow_and_type_changes_rejected(self) -> None:
        data = ROMS[0].read_bytes()
        original = gcn.export_document(data)
        index = next(i for i, f in enumerate(original['fields']) if f['path'] == 'firmware/DefaultEngineClock')
        readonly = next(i for i, f in enumerate(original['fields']) if not f['editable'] and f['kind'] == 'int')
        for modify in (
            lambda d: d['fields'][index].update(offset=0),
            lambda d: d['fields'][index].update(size=1),
            lambda d: d['fields'][0].update(size=True),
            lambda d: d['fields'][index].update(value=-1),
            lambda d: d['fields'][index].update(value=1 << 32),
            lambda d: d['fields'][index].update(value=True),
            lambda d: d['fields'][index].update(value=1.0),
            lambda d: d['fields'][readonly].update(value=0),
            lambda d: d['fields'].pop(),
            lambda d: d['tables'][0].update(raw_hex='00'),
            lambda d: d['source'].update(sha256='0' * 64),
        ):
            document = copy.deepcopy(original)
            modify(document)
            with self.subTest(modify=modify), self.assertRaises(BiosError):
                gcn.import_document(document)

    def test_subsystem_edits_update_the_boot_straps(self) -> None:
        for path in ROMS:
            data = path.read_bytes()
            (device, device_low), (vendor, vendor_low) = gcn.SUBSYSTEM_STRAPS[
                2 if path.name.startswith(('R9285', 'R9380', 'RX')) else 1 if path.name.startswith(('R7260', 'R9290')) else 0]
            document = gcn.export_document(data)
            for name, value in (('subsystem_device', 0x1234), ('subsystem_vendor', 0xfedc)):
                next(f for f in document['fields'] if f['path'] == 'board/' + name)['value'] = value
            output = gcn.import_document(document)
            with self.subTest(path=path.name):
                for at, low, value in ((device, device_low, 0x1234), (vendor, vendor_low, 0xfedc)):
                    old, new = (int.from_bytes(rom[at:at + 4], 'little') for rom in (data, output))
                    self.assertEqual(new >> low & 0xffff, value)
                    self.assertEqual((old ^ new) & ~(0xffff << low), 0, 'The other straps stay as they are')
                self.assertLessEqual(sum(a != b for a, b in zip(data, output)), 4 + 6 + 1)

    def test_conflicting_register_and_bitfield_edits_rejected(self) -> None:
        document = gcn.export_document((ROOT / 'bios/HD7970.XFX.3072.120715.rom').read_bytes())
        parent = next(f for f in document['fields'] if f['name'] == 'CG_FDO_CTRL0')
        child = next(f for f in document['fields'] if f['name'] == 'FDO_STATIC_DUTY')
        parent['value'] ^= 1
        child['value'] ^= 2
        with self.assertRaisesRegex(BiosError, 'Conflicting overlapping'):
            gcn.import_document(document)

    def test_legacy_tables_cannot_target_efi_image(self) -> None:
        from radeation_cli.binary import Image
        data = bytearray((ROOT / 'bios/RX580.Asus.8192.170328.rom').read_bytes())
        image = Image(data)
        table = image.table('data', 4)
        data[60000:60000 + table['size']] = data[table['offset']:table['offset'] + table['size']]
        directory = image.u16(image.header + 32)
        data[directory + 12:directory + 14] = (60000).to_bytes(2, 'little')
        with self.assertRaisesRegex(BiosError, 'outside the legacy PCI image'):
            gcn.export_document(bytes(data))
