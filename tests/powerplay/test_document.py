import json
from collections.abc import Iterable
from pathlib import Path
import unittest
from radeation_cli.powerplay.legacy.binary import PowerPlayError
from radeation_cli.powerplay.legacy.document import read_document, write_table
from radeation_cli.powerplay.legacy.table import Table

SOURCE = (Path(__file__).parent / 'reference/HD6970.ATI.2048.101124.rom.input.bin').read_bytes()


class DocumentTests(unittest.TestCase):
    def edit(self, operations: Iterable[dict] = (), parameters: dict | None = None) -> bytes:
        return write_table(SOURCE, {'format': 'atombios-powerplay-v1', 'operations': list(operations), 'parameters': parameters or {}})

    def test_noop_and_sparse_edit(self) -> None:
        self.assertEqual(write_table(SOURCE, read_document(SOURCE)), Table.parse(SOURCE).encode())
        self.assertEqual(read_document(self.edit(parameters={'voltageDelay': 1234}))['parameters']['voltageDelay']['value'], 1234)

    def test_structural_operations(self) -> None:
        table = Table.parse(SOURCE)
        count = len(table.states)
        result = self.edit([{'action': 'add_state', 'label': 'Balanced'}])
        edited = Table.parse(result)
        self.assertEqual(len(edited.states), count + 1)
        self.assertEqual(edited.states[-1].nonclock.by_name('UILabel').value, 3)
        result = self.edit([{'action': 'add_clock', 'state': i, 'index': 0} for i in range(count)])
        self.assertEqual({len(s.clocks) for s in Table.parse(result).states}, {4})
        result = self.edit([{'action': 'set_fan_enabled', 'enabled': False}])
        self.assertIsNone(Table.parse(result).fan)
        result = self.edit([{'action': 'add_dependency', 'table': 'vddcSCLKTable', 'clock': 50000, 'voltage': 1100}])
        self.assertEqual([p.value for p in Table.parse(result).records['vddcSCLKTable'][-1]], [50000, 1100])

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
