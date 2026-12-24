import copy
import os
from pathlib import Path
import tempfile
import unittest

from radeation_cli import engine
from radeation_cli.binary import Image
from radeation_qt.document import EditorDocument, FieldBinding, POWER_LIMITS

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

    def test_rejected_transactions_preserve_requests_preview_and_origins(self) -> None:
        doc = EditorDocument.load(RX580)
        for edited in (False, True):
            if edited:
                doc.set_values({'pp/fan/0/PWMMin': 2200})
            before = (copy.deepcopy(doc.data), doc.values(), [b.automatic for b in doc.bindings],
                      list(doc.undo_stack), list(doc.redo_stack))
            reference = next(b for b in doc.bindings if b.key.startswith('pp/mclk_dependency/')
                             and b.name == 'VddcInd')
            for proposals in ({'pp/fan/0/PWMMin': -1},
                              {'pp/fan/0/PWMMin': 2300, reference.key: 255}):
                with self.assertRaises(Exception):
                    doc.set_values(proposals)
                self.assertEqual((doc.data, doc.values(), [b.automatic for b in doc.bindings],
                                  doc.undo_stack, doc.redo_stack), before)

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

    def test_modern_and_combios_have_no_automatic_editable_proposals(self) -> None:
        for filename in ('RXVega64.AMD.8192.170320.rom', 'RX5700XT.Dicasver.8192.230213.rom',
                         'RX6700XT.Biostar.12288.210125.rom', 'RX7700XT.XFX.12288.230801.rom',
                         'RX9070XT.PowerColor.16384.250813.rom', 'R9700.R300.021024.rom'):
            with self.subTest(filename=filename):
                doc = EditorDocument.load(ROOT / 'bios' / filename)
                self.assertEqual(doc._automatic_values({}), {})
                self.assertEqual(engine.import_document(doc.data), (ROOT / 'bios' / filename).read_bytes())

    def test_exact_allowlist_scaled_signed_storage_and_clock_instances(self) -> None:
        def binding(key, value, **metadata):
            return FieldBinding(key, dict(value=value, **metadata), key.rsplit('/', 1)[-1],
                                '', 'PowerPlay', True, value)
        doc = EditorDocument.__new__(EditorDocument)
        doc.bindings = [binding('pp/1/header/0/PowerControlLimit', 2, size=2, divisor=100),
                        binding('pp/1/powertune/0/TDC', 2, bits=16, signed=True, divisor=4),
                        binding('pp/1/powertune/0/TemperatureLimitHotspot', 90, bits=16),
                        binding('pp/1/ppm/0/DGpuUlvPower', 20, bits=32),
                        binding('pp/1/vq_budgeting/0/SustainableSOCPowerLimitLow', 20, bits=32),
                        binding('pp/1/vq_budgeting/0/SustainableSOCPowerLimitHigh', 30, bits=32),
                        binding('pp/1/header/0/MaxODMemoryClock', 1, bits=8),
                        binding('pp/1/header/0/MaxODEngineClock', 1, bits=16),
                        binding('pp/1/mclk_dependency/0/Mclk', 250, bits=16),
                        binding('pp/1/sclk_dependency/0/Sclk', 100, bits=16),
                        binding('pp/2/sclk_dependency/0/Sclk', 10000, bits=16),
                        binding('pp/1/fake/0/PowerControlLimit', 2, bits=32)]
        doc.by_key = {b.key: b for b in doc.bindings}
        proposals = doc._automatic_values({'pp/1/sclk_dependency/0/Sclk': 200})
        self.assertEqual(proposals, {'pp/1/header/0/PowerControlLimit': 6553400,
                                    'pp/1/powertune/0/TDC': 131064,
                                    'pp/1/vq_budgeting/0/SustainableSOCPowerLimitLow': 4294967294,
                                    'pp/1/vq_budgeting/0/SustainableSOCPowerLimitHigh': 4294967294,
                                    'pp/1/header/0/MaxODMemoryClock': 255,
                                    'pp/1/header/0/MaxODEngineClock': 240})
        for key, value in proposals.items():
            self.assertEqual(doc.by_key[key].parse(value), value)


try:
    os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QLineEdit
    from radeation_qt.app import MainWindow
    from radeation_qt.widgets import AUTOMATIC_HIGHLIGHT, HIGHLIGHT, Spreadsheet
    HAS_QT = True
except ImportError:
    HAS_QT = False


@unittest.skipUnless(HAS_QT, 'Install requirements-qt.txt for Qt integration checks')
class AutomaticAdjustmentQtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_main_window_typing_colors_editability_and_undo(self) -> None:
        window = MainWindow()
        self.assertTrue(window.open_path(str(RX580)))
        window.show()
        doc = window.document
        original = doc.values()
        self.assertFalse(any('tweak' in action.text().lower() for action in window.actions.values()))
        self.assertFalse(any('tweak' in window.tabs.tabText(i).lower() for i in range(window.tabs.count())))
        tab = next(i for i in range(window.register_tabs.count()) if window.register_tabs.tabText(i) == 'PowerPlay')
        window.tabs.setCurrentWidget(window.register_tabs)
        window.register_tabs.setCurrentIndex(tab)
        table = window.register_tabs.widget(tab).findChild(Spreadsheet)
        proxy, model = table.model(), table.model().sourceModel()
        row = next(i for i, b in enumerate(model.bindings) if b.key == 'pp/fan/0/PWMMin')
        index = proxy.mapFromSource(model.index(row, 2))
        table.scrollTo(index)
        table.setCurrentIndex(index)
        table.edit(index)
        self.app.processEvents()
        editor = table.findChild(QLineEdit)
        self.assertIsNotNone(editor)
        editor.selectAll()
        QTest.keyClicks(editor, '2200')
        QTest.keyClick(editor, Qt.Key_Return)
        self.app.processEvents()
        for key, expected, editable in (('pp/fan/0/PWMMin', HIGHLIGHT, True),
                                        ('pp/powertune/0/TDP', AUTOMATIC_HIGHLIGHT, True),
                                        ('board/checksum', AUTOMATIC_HIGHLIGHT, False)):
            category = doc.by_key[key].category
            page = next(window.register_tabs.widget(i) for i in range(window.register_tabs.count())
                        if window.register_tabs.tabText(i) == category)
            sheet = page.findChild(Spreadsheet)
            source = sheet.model().sourceModel()
            r = next(i for i, b in enumerate(source.bindings) if b.key == key)
            cell = source.index(r, 2)
            self.assertEqual(source.data(cell, Qt.BackgroundRole).name(), expected)
            self.assertEqual(bool(source.flags(cell) & Qt.ItemIsEditable), editable)
        window.undo()
        self.assertEqual(doc.values(), original)
        self.assertFalse(any(b.automatically_changed for b in doc.bindings))
        window.redo()
        self.assertTrue(doc.by_key['pp/powertune/0/TDP'].automatically_changed)
        window.undo()
        window.close()
