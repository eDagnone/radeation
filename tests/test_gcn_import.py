"""GCN imports compare documents without serializing them, and still accept and reject the same ones."""
import copy
import json
from pathlib import Path
import unittest

from radeation_cli import engine, gcn, gcn_vram, powerplay
from radeation_cli.binary import BiosError, Image
from radeation_cli.gcn_fields import Fields, bit_layout

ROOT = Path(__file__).resolve().parents[1]
ROMS = [ROOT / 'bios' / name for name in ('R9290X.Asus.4096.140805.rom', 'RX580.Asus.8192.170328.rom',
                                          'HD7970.XFX.3072.120715.rom')]
METADATA = 'BIOS source or field metadata changed; edit values only'
PP_METADATA = 'PowerPlay source or layout metadata changed; structural edits are unsupported'


def by_path(document: dict, path: str) -> dict:
    return next(field for field in document['fields'] if field['path'] == path)


class GcnImportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.roms = [path.read_bytes() for path in ROMS]
        cls.exports = [gcn.export_document(data) for data in cls.roms]

    def rejects(self, message: str, modify, number: int = 0) -> None:
        document = copy.deepcopy(self.exports[number])
        modify(document)
        with self.assertRaises(BiosError) as caught:
            gcn.import_document(document, baseline=self.exports[number])
        self.assertEqual(str(caught.exception), message)

    def test_every_number_in_a_field_has_its_type_checked(self) -> None:
        for export in self.exports:
            covered = {*gcn._KEY_TYPES, 'source', 'value', 'choices', 'allowed_values'}
            for field in export['fields']:
                for key, value in field.items():
                    if key in gcn._KEY_TYPES:
                        self.assertIs(type(value), gcn._KEY_TYPES[key])
                    elif key not in covered:
                        self.assertIs(type(value), str, key)

    def test_equal_numbers_of_other_types_are_rejected(self) -> None:
        clock = 'firmware/DefaultEngineClock'
        literal = next(field['path'] for field in self.exports[0]['fields'] if 'source' in field)
        one_bit = next(field['path'] for field in self.exports[0]['fields'] if field.get('bits') == 1)
        for path, key, value in ((clock, 'offset', float), (clock, 'size', float), (clock, 'low', bool),
                                 (clock, 'low', float), (clock, 'signed', int), (clock, 'editable', int),
                                 (one_bit, 'bits', bool), (literal, 'offset', float)):
            def modify(document):
                field = by_path(document, path)
                changed = value(field[key])
                self.assertEqual(changed, field[key])
                field[key] = changed
            with self.subTest(path=path, key=key, value=value):
                self.rejects(METADATA, modify)

        def modify_source(document):
            source = by_path(document, literal)['source']
            source['offset'] = float(source['offset'])
        self.rejects(METADATA, modify_source)
        self.rejects(METADATA, lambda d: d['pci_images'][0].update(offset=False))
        self.rejects(METADATA, lambda d: d['tables'][0].update(index=float(d['tables'][0]['index'])))
        self.rejects(METADATA, lambda d: d['source'].update(size=float(d['source']['size'])))
        self.rejects(PP_METADATA, lambda d: d['powerplay']['source'].update(size=float(d['source']['size'])))
        bit = next(field['path'] for field in self.exports[0]['fields']
                   if field.get('bits') == 1 and field['editable'] and field['value'] in (0, 1))
        for kind in (bool, float):
            self.rejects(f'{bit} must be an integer in 0..1',
                         lambda d: by_path(d, bit).update(value=kind(by_path(d, bit)['value'])))

    def test_tampered_documents_keep_their_messages(self) -> None:
        clock = 'firmware/DefaultEngineClock'
        fan = lambda d: d['powerplay']['sections']['fan']['records'][0]
        for message, modify in (
            (METADATA, lambda d: by_path(d, clock).update(name='x')),
            (METADATA, lambda d: by_path(d, clock).update(extra=None)),
            (METADATA, lambda d: by_path(d, clock).pop('unit')),
            ('board/rom_size is read-only', lambda d: d['fields'].__setitem__(slice(0, 2), d['fields'][1::-1])),
            (METADATA, lambda d: d['tables'][0].update(raw_hex='00')),
            (METADATA, lambda d: d['decompiler'].update(functions=0)),
            (METADATA, lambda d: d.update(extra=1)),
            (METADATA, lambda d: d.pop('pci_images')),
            ('Edit values in a complete exported fields array', lambda d: d['fields'].pop()),
            ('Every field requires its original metadata and a value', lambda d: by_path(d, clock).pop('value')),
            ('Every field requires its original metadata and a value', lambda d: d['fields'].__setitem__(5, 5)),
            ('firmware/header/structuresize is read-only',
             lambda d: by_path(d, 'firmware/header/structuresize').update(value=1)),
            (PP_METADATA, lambda d: d['powerplay']['sections'].pop('fan') and d['powerplay']['sections'].update(
                fan=dict(self.exports[0]['powerplay']['sections']['fan'], offset=1))),
            (PP_METADATA, lambda d: d['powerplay']['sections'].update(extra={})),
            (PP_METADATA, lambda d: d['powerplay']['table'].update(raw_hex='')),
            ('PowerPlay structural edits are unsupported', lambda d: d['powerplay']['sections'].pop('fan')),
            ('Missing PowerPlay field TMin', lambda d: fan(d)['fields'].pop('TMin')),
            ('TMin must be an integer in 0..65535', lambda d: fan(d)['fields']['TMin'].update(value=1.5)),
            ('Structural field StructureSize cannot be edited',
             lambda d: d['powerplay']['sections']['header']['records'][0]['fields']['StructureSize'].update(value=1)),
            ('Malformed PowerPlay JSON document', lambda d: d.pop('powerplay')),
        ):
            with self.subTest(message=message):
                self.rejects(message, modify)

    def test_reordered_json_is_the_same_document(self) -> None:
        for data, export in zip(self.roms, self.exports):
            document = json.loads(json.dumps(export, sort_keys=True))
            self.assertNotEqual(list(document), list(export))
            self.assertEqual(gcn.import_document(document, baseline=export), data)

    def test_apply_returns_the_export_of_its_output(self) -> None:
        for data, export in zip(self.roms, self.exports):
            before = json.dumps(export)
            timing = next(field['path'] for field in export['fields']
                          if field['path'].startswith('vram/mem_clk_patch/') and field['editable'] and field['bits'] > 2)
            for path in (timing, 'firmware/DefaultEngineClock', 'board/strings/0', None):
                document = copy.deepcopy(export)
                if path:
                    field = by_path(document, path)
                    field['value'] = 'TEST' if field['kind'] == 'string' else field['value'] ^ 1
                else:
                    document['powerplay']['sections']['fan']['records'][0]['fields']['TMin']['value'] ^= 1
                supplied = json.dumps(document)
                for baseline in (export, None):
                    with self.subTest(path=path, baseline=baseline is not None):
                        output, refreshed = engine.apply_document(document, baseline=baseline)
                        self.assertNotEqual(output, data)
                        self.assertEqual(output, engine.import_document(document))
                        self.assertEqual(json.dumps(refreshed), json.dumps(engine.export_document(output)))
                self.assertEqual(json.dumps(document), supplied)
            output, refreshed = engine.apply_document(copy.deepcopy(export), baseline=export)
            self.assertEqual(output, data)
            self.assertIs(refreshed, export)
            self.assertEqual(json.dumps(export), before)

    def test_vram_fields_are_read_again_for_another_device(self) -> None:
        data = self.roms[0]
        image = Image(data)
        changed = bytearray(data)
        changed[image.pcir + 6:image.pcir + 8] = b'\x98\x67'
        changed = bytes(changed)
        self.assertNotEqual(gcn_vram.inputs(image), gcn_vram.inputs(Image(changed)))
        self.assertEqual(json.dumps(gcn._export(changed, (data, self.exports[0]))),
                         json.dumps(gcn.export_document(changed)))

    def test_exports_do_not_share_register_layouts(self) -> None:
        first = gcn.export_document(self.roms[0])
        for field in first['fields']:
            field.update(name='changed', extra=True)
        self.assertEqual(json.dumps(gcn.export_document(self.roms[0])), json.dumps(self.exports[0]))

    def test_shared_layouts_match_single_fields(self) -> None:
        data = bytes.fromhex('0f80fea5')
        single, shared = Fields(data), Fields(data)
        layouts = []
        for name, low, bits, signed in (('a', 0, 4, True), ('b', 4, 12, False), ('c', 15, 1, True), ('d', 0, 32, True)):
            single.add('p/' + name, 'g', name, 0, 4, low=low, bits=bits, signed=signed, unit='u', reason='r')
            layouts.append(bit_layout(name, name, 4, low=low, bits=bits, signed=signed, unit='u', reason='r'))
        shared.add_bits('p', 'g', 0, 4, tuple(layouts))
        self.assertEqual(json.dumps(shared.items), json.dumps(single.items))
        with self.assertRaisesRegex(BiosError, 'Duplicate field path p/a'):
            shared.add_bits('p', 'g', 0, 4, tuple(layouts))
        with self.assertRaisesRegex(BiosError, 'exceeds BIOS size'):
            shared.add_bits('q', 'g', 1, 4, tuple(layouts))
        with self.assertRaisesRegex(BiosError, 'Invalid bit range'):
            bit_layout('e', 'e', 4, low=30, bits=3)

    def test_supplied_powerplay_document_is_not_modified(self) -> None:
        document = copy.deepcopy(self.exports[1]['powerplay'])
        original = powerplay.read_document(self.roms[1])
        entry = document['sections']['sclk_dependency']['records'][0]['fields']['Sclk']
        entry['value'] += 1
        before = json.dumps(document), json.dumps(original)
        self.assertEqual(powerplay.write_table(self.roms[1], document, original=original),
                         powerplay.write_table(self.roms[1], document))
        self.assertEqual((json.dumps(document), json.dumps(original)), before)


if __name__ == '__main__':
    unittest.main()
