import copy
from pathlib import Path
import tempfile
import unittest

from radeation_cli import engine
from radeation_cli.binary import Image
from radeation_qt.document import EditorDocument, POWER_LIMITS

ROOT = Path(__file__).resolve().parents[1]
RX580 = ROOT / 'bios/RX580.Asus.8192.170328.rom'


class AutomaticAdjustmentTests(unittest.TestCase):
    def test_first_edit_undo_redo_reset_and_explicit_precedence(self) -> None:
        doc = EditorDocument.load(RX580)
        original = copy.deepcopy(doc.data)
        baseline = doc.values()
        direct = doc.by_key['pp/fan/0/PWMMin']
        power = doc.by_key['pp/powertune/0/TDP']
        self.assertFalse(doc.set_values({direct.key: direct.value}))
        self.assertFalse(doc.undo_stack)
        self.assertEqual(doc.data, original)
        doc.set_values({direct.key: direct.value + 1})
        after = doc.values()
        origins = [b.automatic for b in doc.bindings]
        self.assertTrue(power.automatically_changed)
        self.assertFalse(direct.automatically_changed)
        self.assertEqual(power.value, 65534)
        doc.undo()
        self.assertEqual(doc.values(), baseline)
        self.assertEqual(doc.data, original)
        self.assertFalse(any(b.automatic for b in doc.bindings))
        doc.redo()
        self.assertEqual(doc.values(), after)
        self.assertEqual([b.automatic for b in doc.bindings], origins)
        self.assertTrue(doc.set_values({power.key: power.value}))
        self.assertFalse(power.automatically_changed)
        doc.undo()
        self.assertTrue(power.automatically_changed)
        doc.set_values({direct.key: '', power.key: 200})
        self.assertEqual(direct.value, direct.original)
        self.assertEqual(power.value, 200)
        self.assertFalse(power.automatically_changed)
        self.assertEqual(doc.by_key['pp/powertune/0/TDC'].value, 65534)
        self.assertTrue(doc.by_key['pp/powertune/0/TDC'].automatically_changed)
        doc.set_values({direct.key: direct.original + 2})
        self.assertEqual(power.value, 65534)
        self.assertTrue(power.automatically_changed)
        doc.set_values({power.key: ''})
        self.assertEqual(power.value, power.original)
        self.assertFalse(power.automatically_changed)

    def test_real_power_limits_roundtrip_exact_storage_and_metadata(self) -> None:
        names = ('RX580.Asus.8192.170328.rom', 'R9290X.Asus.4096.140805.rom',
                 'R7260X.Asus.2048.140611.rom', 'HD7970.XFX.3072.120715.rom')
        for name in names:
            with self.subTest(name=name), tempfile.TemporaryDirectory() as folder:
                doc = EditorDocument.load(ROOT / 'bios' / name)
                limits = [b for b in doc.bindings if b.editable and b.key.startswith('pp/')
                          and b.name in POWER_LIMITS.get(b.key.split('/')[-3], set())]
                required = {'pp/header/0/PowerControlLimit'} if name.startswith('RX580') else {
                    'pp/header/0/TDPLimit', 'pp/header/0/NearTDPLimit', 'pp/header/0/TDPODLimit'}
                if not name.startswith('HD'):
                    required |= {f'pp/powertune/0/{field}' for field in
                                 ('TDP', 'ConfigurableTDP', 'TDC', 'BatteryPowerLimit',
                                  'SmallPowerLimit', 'MaximumPowerDeliveryLimit')}
                if name.startswith('RX580'):
                    required |= {'pp/powertune/0/EDCLimit', 'pp/powertune/0/BoostPowerLimit'}
                self.assertEqual({b.key for b in limits}, required)
                protected = {b.key: b.value for b in doc.bindings if b.editable and
                             b.key.startswith('pp/') and b not in limits and
                             b.name not in ('MaxODEngineClock', 'MaxODMemoryClock',
                                            'MaxEngineClock', 'MaxMemoryClock')}
                trigger = next(b for b in doc.bindings if b.editable and b.key.startswith('pp/')
                               and b.name in ('EngineClock', 'Sclk', 'Clock'))
                protected.pop(trigger.key, None)
                metadata = [{k: v for k, v in b.entry.items() if k != 'value'} for b in doc.bindings]
                doc.set_values({trigger.key: trigger.value + 1})
                for key, value in protected.items():
                    binding = doc.by_key[key]
                    self.assertEqual(binding.entry['value'], value, key)
                    if name == 'HD7970.XFX.3072.120715.rom' and key == 'pp/vddc_sclk_dependency/4/Clock':
                        self.assertEqual(binding.value, trigger.value)
                        self.assertTrue(binding.automatically_changed)
                    else:
                        self.assertEqual(binding.value, value, key)
                output = engine.import_document(doc.data)
                for b in limits:
                    expected = (1 << b.entry['bits']) - 2
                    self.assertEqual(b.value, expected)
                    width = b.entry['bits'] // 8
                    offset = Image(output).table('data', 15)['offset'] + b.entry['offset']
                    self.assertEqual(output[offset:offset + width], expected.to_bytes(width, 'little'))
                    self.assertTrue(b.automatically_changed)
                for suffix in ('json', 'rom'):
                    path = Path(folder) / ('edited.' + suffix)
                    doc.save(path, rom=suffix == 'rom')
                    reopened = EditorDocument.load(path)
                    self.assertEqual(engine.import_document(reopened.data), output)
                    for key in protected:
                        self.assertEqual(reopened.by_key[key].value, doc.by_key[key].value, key)
                    for b in limits:
                        self.assertEqual(reopened.by_key[b.key].value, b.value)
                        self.assertFalse(reopened.by_key[b.key].automatically_changed)
                self.assertEqual([{k: v for k, v in b.entry.items() if k != 'value'}
                                  for b in doc.bindings], metadata)
