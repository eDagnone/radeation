"""Test the warnings about values that the BIOS replaces at startup, and about images read from memory."""
import contextlib
import io
import os
from pathlib import Path
import tempfile
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from PySide6.QtWidgets import QApplication, QLabel

from radeation_cli.combios import startup as combios_startup
from radeation_cli.__main__ import main
from radeation_qt.app import MainWindow
from radeation_qt.document import EditorDocument

BIOS = Path(os.environ.get('RADEATION_EVAL_BIOS', Path(__file__).resolve().parents[1] / 'bios'))
T2 = 'ATI Mobility FireGL T2__ThinkPad_1RUJ31US.bin'
X600 = 'ATI Mobility Radeon X600__ThinkPad_T43-R52.bin'
M7500 = 'ATI Mobility Radeon 7500__ThinkPad_1NUJ07US.bin'
R9700 = 'R9700.R300.021024.rom'
DUMP = 'ATI Radeon 8500__8500AIW.VBI'
CALLS = {DUMP, 'ATI Radeon 7200__radeon7200_155-155mhz.VBI', 'ati-radeon-7200-32mb-sdr.BIN',
         'video__ati_rage128__FuryMAXX_zerostate.VBI', 'video__ati_rage128__Rage128gl_xpert128pci_zerostate.VBI',
         'video__ati_rage128__Rage128progl_zerostate.VBI'}
TV_DUMP = 'ATI Radeon 9600 Pro__9600PRO_Sapphire_392-446mhz.VBI'
TV_READY = {TV_DUMP, 'ATI Radeon 9000 PRO__HIS_275-500mhz.VBI', 'ATI Radeon 9500 PRO__9500pro.vbi',
            'ATI Radeon 9700 PRO__9700PRO.VBI', 'ATI Radeon 9800 Pro__RAD9800.VBI', 'ATI Radeon X300 SE__x300se.VBI',
            'ATI Radeon X600__X600_sapphire.VBI'}


def path(name: str) -> Path:
    if not (BIOS / name).is_file():
        raise unittest.SkipTest(f'{name} unavailable')
    return BIOS / name


class StartupTests(unittest.TestCase):
    def test_synthetic_dump(self) -> None:
        data = bytearray(0x300)
        data[0x100:0x107] = bytes.fromhex('2ec70600029090')
        self.assertEqual(combios_startup.dump_warning(data), [])
        data[0x200:0x203] = b'\x90' * 3
        self.assertEqual(combios_startup.removed_calls(data), [0x200])
        self.assertIn('at 0x200.', combios_startup.dump_warning(data)[0])

    def test_only_dumps_are_reported(self) -> None:
        path(R9700)
        found = {item.name: warning[0] for item in BIOS.iterdir()
                 if item.is_file() and (warning := combios_startup.dump_warning(item.read_bytes()))}
        self.assertEqual(set(found), {name for name in CALLS | TV_READY if (BIOS / name).is_file()})
        for name, warning in found.items():
            self.assertEqual('removed' in warning, name in CALLS, name)
            self.assertEqual('TV-out' in warning, name in TV_READY or 'Rage128gl' not in name and 'MAXX' not in name, name)

    def test_tv_standard(self) -> None:
        def note(name: str) -> str:
            document = EditorDocument.load(path(name))
            note = document.by_key['tv.standard'].note
            self.assertEqual(any('default TV standard' in warning for warning in document.warnings), bool(note))
            return note

        self.assertIn('NTSC or PAL', note('ATI Radeon 9000 PRO__Sap9000P-128.bin'))  # Two fixed values
        self.assertIn('NTSC or PAL', note('ATI Radeon 9600 Pro__gc_r9600p_vivo.rom'))  # Only while the marker is N
        self.assertEqual(note(TV_DUMP), '')  # The same code, but the marker is already T
        self.assertEqual(note(R9700), '')

    def test_notes(self) -> None:
        document = EditorDocument.load(path(T2))
        notes = {binding.key: binding.note for binding in document.bindings if binding.note}
        self.assertEqual({key for key in notes if key.startswith('memory.')}, set(document.timing_paths))
        self.assertEqual({key for key in notes if not key.startswith('memory.')}, {
            'powerplay.0.sclk', 'powerplay.0.mclk', 'powerplay.0.low_voltage', 'powerplay.1.sclk', 'powerplay.1.mclk'})
        self.assertTrue(notes['memory.timings.tras'].endswith('Values in the sets: 3 (set 1, 3), 2 (set 2, 4, 5).'))
        self.assertIn('27000 (set 1, 2, 5), 34800 (set 3, 4)', notes['powerplay.1.sclk'])
        self.assertIn('system BIOS', notes['powerplay.0.sclk'])
        self.assertEqual(len(document.warnings), 1)

    def test_notes_do_not_lock_the_fields(self) -> None:
        document = EditorDocument.load(path(X600))  # Selector value 4 has no set, so the main image applies.
        key = 'memory.timings.tras'
        self.assertIn('4 (set 1, 2, 3, 5, 6, 7)', document.by_key[key].note)
        document.set_values({key: 5})
        self.assertEqual(EditorDocument._from_rom(document.build()).by_key[key].value, 5)

    def test_damaged_library(self) -> None:
        data = bytearray(path(T2).read_bytes())
        data[0x10000:0x10004] = b'ITA8'  # The same checksum
        document = EditorDocument._from_rom(bytes(data))
        self.assertFalse(any(b.note for b in document.bindings if b.key.startswith('memory.')))

    def test_only_power_states(self) -> None:
        document = EditorDocument.load(path(M7500))
        self.assertEqual({binding.key for binding in document.bindings if binding.note},
                         {'powerplay.0.sclk', 'powerplay.0.mclk', 'powerplay.0.low_voltage'})
        self.assertNotIn('memory timings', document.warnings[0])

    def test_other_images(self) -> None:
        document = EditorDocument.load(path(R9700))
        self.assertEqual((document.warnings, [b for b in document.bindings if b.note]), ([], []))

    def test_editor_shows_warnings(self) -> None:
        application = QApplication.instance() or QApplication([])
        window = MainWindow()

        def banner() -> str:
            application.processEvents()
            labels = [label.text() for label in window.centralWidget().findChildren(QLabel)]
            return '\n'.join(text for text in labels if text.startswith('This '))

        for name, expected in ((DUMP, 'read from memory'), (T2, 'its memory timings and PowerPlay states'), (R9700, '')):
            self.assertTrue(window.open_path(path(name)))
            self.assertIn(expected, banner())
            self.assertEqual(bool(banner()), bool(expected))
        window.close()

    def test_cli_prints_warnings(self) -> None:
        def run(*arguments: object) -> str:
            errors = io.StringIO()
            with contextlib.redirect_stderr(errors), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main([str(argument) for argument in arguments]), 0)
            return errors.getvalue()

        self.assertIn('read from memory', run('inspect', path(DUMP)))
        self.assertEqual(run('inspect', path(R9700)), '')
        with tempfile.TemporaryDirectory() as folder:
            project, rom = Path(folder) / 'project.json', Path(folder) / 'edited.rom'
            self.assertIn('its memory timings and PowerPlay states', run('export', path(T2), project))
            document = EditorDocument.load(project)
            document.set_values({'memory.timings.tras': 4})
            document.save(Path(folder) / 'edited.json')
            self.assertIn('radeation: memory.timings.tras: An edit has no effect', run(
                'import', Path(folder) / 'edited.json', rom))


if __name__ == '__main__':
    unittest.main()
