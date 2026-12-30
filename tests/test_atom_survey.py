"""The per-table survey must report exactly what a full decompilation would."""
from pathlib import Path
import random
import unittest
from unittest.mock import patch

from radeation_cli.atombios import command_fields as atom_command_fields, decompile as atom_decompile
from radeation_cli.atombios.decompile import decompile_rom, lift_table, render_function, survey_rom, survey_table
from radeation_cli.atombios.disasm import decode_instruction, disassemble_table
from radeation_cli.binary import BiosError, Image


ROOT = Path(__file__).resolve().parents[1]
NAMES = ('RX580.Asus.8192.170328.rom', 'R9290X.Asus.4096.140805.rom',
         'HD6970.ATI.2048.101124.rom', 'X1800XT.PowerColor.256.051123.rom')


def reference(data: bytes) -> tuple:
    """Derive the survey's claims from the lifted and checked program."""
    try:
        program = decompile_rom(data)
    except BiosError as error:
        return (str(error),)
    literals = []
    for function in program.functions:
        if not function.complete or function.alias_of is not None:
            continue
        table = function.table
        raw = data[table['offset']:table['offset'] + table['size']]
        for source in function.instructions:
            instruction = decode_instruction(raw, source.table_offset)
            name, operands = instruction['name'], instruction['operands']
            if name in ('DELAY_MS', 'DELAY_US') or (name == 'MOVE' and operands[-1]['space'] == 'IMM'
                                                    and operands[0]['space'] in ('REG', 'PLL', 'MC', 'PS')):
                literals.append((table['index'], function.name, source.rom_offset,
                                 table['offset'] + operands[-1]['encoded_offset'], operands[-1]['encoded_size']))
    return program.complete, list(program.coverage.items()), len(program.functions), literals


def surveyed(data: bytes) -> tuple:
    try:
        status, rows = atom_command_fields._literals.__wrapped__(data)
    except BiosError as error:
        return (str(error),)
    return (status['bytecode_complete'], list(status['coverage'].items()), status['functions'],
            [(r['table_index'], r['group'].removeprefix('Decompiled / '), r['source']['instruction_offset'],
              r['offset'], r['size']) for r in rows])


class AtomSurveyTests(unittest.TestCase):
    def test_every_decodable_instruction_lifts(self) -> None:
        """The survey calls a table complete without lifting it, which this makes safe."""
        decoded = 0
        for opcode in range(256):
            for attribute in range(256):
                # Zero operands; a SWITCH also needs its end marker right after its one operand.
                for operands in (bytes(12), b'\0\x5a\x5a' + bytes(8), b'\0\0\x5a\x5a' + bytes(8),
                                 b'\0\0\0\0\x5a\x5a' + bytes(8)):
                    body = bytes((opcode, attribute)) + operands
                    raw = (len(body) + 6).to_bytes(2, 'little') + b'\1\1\x08\x08' + body
                    try:
                        instruction = decode_instruction(raw, 6)
                    except BiosError:
                        continue
                    decoded += 1
                    report = dict(instructions=[instruction], errors=[])
                    function = lift_table(raw, report=report, present_tables={0})
                    self.assertEqual(function.unlifted, [], (opcode, attribute))
        self.assertGreater(decoded, 100_000)

    def test_real_images_match_the_decompiler(self) -> None:
        for name in NAMES:
            with self.subTest(name=name):
                data = (ROOT / 'bios' / name).read_bytes()
                self.assertEqual(surveyed(data), reference(data))
                for function in decompile_rom(data).functions:
                    planned = function.coverage['goto_fallbacks']
                    self.assertEqual(render_function(function).count('goto L_'), planned)

    def test_edited_images_match_a_cold_decompilation(self) -> None:
        random_ = random.Random(170328)
        outcomes = set()
        for name in NAMES:
            data = (ROOT / 'bios' / name).read_bytes()
            survey_rom(data)
            image = Image(data)
            commands = [t for t in image.tables if t['kind'] == 'command']
            values = [t for t in image.tables if t['kind'] == 'data']
            directory = image.u16(image.header + 30) + 4
            for step in range(24):
                edited = bytearray(data)
                table, other = random_.choice(commands), random_.choice(commands)
                slot = directory + 2 * table['index']
                kind = ('code', 'code', 'data', 'absent', 'alias', 'overlap', 'size', 'directory end')[step % 8]
                if kind == 'code':
                    edited[table['offset'] + random_.randrange(6, table['size'])] = random_.randrange(256)
                elif kind == 'data':
                    target = random_.choice(values)
                    edited[target['offset'] + random_.randrange(4, target['size'])] ^= 0xff
                elif kind == 'absent':
                    edited[slot:slot + 2] = bytes(2)
                elif kind == 'alias':
                    edited[slot:slot + 2] = other['offset'].to_bytes(2, 'little')
                elif kind == 'overlap':
                    start = other['offset'] + random_.randrange(6, other['size'])
                    edited[start:start + 2] = random_.choice((5, 6, 40, 200)).to_bytes(2, 'little')
                    edited[slot:slot + 2] = start.to_bytes(2, 'little')
                elif kind == 'size':
                    size = random_.choice((4, 6, table['size'] - 1, table['size'] + 9))
                    edited[table['offset']:table['offset'] + 2] = size.to_bytes(2, 'little')
                else:
                    # Calls to the entries cut off here are errors, not absent tables.
                    edited[directory - 4:directory - 2] = (4 + 2 * random_.randrange(82)).to_bytes(2, 'little')
                with self.subTest(name=name, step=step, kind=kind):
                    result = surveyed(bytes(edited))
                    self.assertEqual(result, reference(bytes(edited)))
                    outcomes.add(result[0] if type(result[0]) is bool else 'error')
        self.assertEqual(outcomes, {True, False, 'error'})

    def test_an_edit_decodes_only_the_table_it_changed(self) -> None:
        data = (ROOT / 'bios' / NAMES[0]).read_bytes()
        survey_table.cache_clear()
        _, rows = atom_command_fields._literals.__wrapped__(data)
        with patch.object(atom_decompile, 'disassemble_table', wraps=disassemble_table) as decode:
            edited = bytearray(data)
            edited[-1] ^= 1
            survey_rom(bytes(edited))
            self.assertEqual(decode.call_count, 0)
            edited[next(row for row in rows if row['editable'])['offset']] ^= 1
            survey_rom(bytes(edited))
            self.assertEqual(decode.call_count, 1)


if __name__ == '__main__':
    unittest.main()
