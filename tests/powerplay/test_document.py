from collections.abc import Iterable
from pathlib import Path
import unittest
from radeation_cli.powerplay.legacy.binary import PowerPlayError
from radeation_cli.powerplay.legacy.document import read_document, write_table

SOURCE = (Path(__file__).parent / 'reference/HD6970.ATI.2048.101124.rom.input.bin').read_bytes()


class DocumentTests(unittest.TestCase):
    def edit(self, operations: Iterable[dict] = (), parameters: dict | None = None) -> bytes:
        return write_table(SOURCE, {'format': 'atombios-powerplay-v1', 'operations': list(operations), 'parameters': parameters or {}})

    def test_reject_invalid_document_and_operation(self) -> None:
        doc = read_document(SOURCE)
        doc['source_sha256'] = 'bad'
        with self.assertRaises(PowerPlayError):
            write_table(SOURCE, doc)
        for operations in ([{'action': 'bogus'}], [{'action': 'add_clock', 'state': 0, 'index': -1}],
                           [{'action': 'add_clock', 'state': 0, 'index': 0}],
                           [{'action': 'set_fan_enabled', 'enabled': 1}],
                           [{'action': 'add_cac_leakage', 'voltage': -1, 'leakage': 1}]):
            with self.assertRaises(PowerPlayError):
                self.edit(operations)
        for params in ({'unknown': 1}, {'voltageDelay': True}, {'voltageDelay': 65536}):
            with self.assertRaises(PowerPlayError):
                self.edit(parameters=params)
        doc = read_document(SOURCE)
        doc['parameters']['voltageDelay'].update(value=65536, maximum=999999, bit_mask=999999)
        with self.assertRaises(PowerPlayError):
            write_table(SOURCE, doc)
