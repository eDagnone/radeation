"""Read-only ATOM bytecode disassembly, following Linux v6.12 atom.c/atom.h.

Run: python3 -m radeation_cli.atombios.disasm BIOS.rom [--table INDEX]
JSON goes to stdout. Branch targets are relative to the command-table header;
ROM offsets are also supplied. REG operands depend on runtime reg_block and IO
mode, ID operands on data_block, and FB operands on fb_base. No hardware is read.

References:
https://github.com/torvalds/linux/blob/v6.12/drivers/gpu/drm/amd/amdgpu/atom.c
https://github.com/torvalds/linux/blob/v6.12/drivers/gpu/drm/amd/amdgpu/atom.h
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re

from ..binary import BiosError, Image


_WIDTH = (4, 2, 2, 2, 1, 1, 1, 1)
_LOW = (0, 0, 8, 16, 0, 8, 16, 24)
_DST_ALIGN = ((0, 0, 0, 0), (1, 2, 3, 0), (1, 2, 3, 0), (1, 2, 3, 0),
              (4, 5, 6, 7), (4, 5, 6, 7), (4, 5, 6, 7), (4, 5, 6, 7))
_SPACES = ('REG', 'PS', 'WS', 'FB', 'ID', 'IMM', 'PLL', 'MC')
# Name, encoded size, bits and low bit of an operand by [space][alignment].
_OPERANDS = tuple(tuple((name, width if name == 'IMM' else 2 if name in ('REG', 'ID') else 1,
                         8 * width, 0 if name == 'IMM' else low) for width, low in zip(_WIDTH, _LOW))
                  for name in _SPACES)
_DESTINATIONS = (0, 1, 2, 3, 6, 7)
_GROUPS = {
    1: 'MOVE', 7: 'AND', 13: 'OR', 19: 'SHIFT_LEFT', 25: 'SHIFT_RIGHT',
    31: 'MUL', 37: 'DIV', 43: 'ADD', 49: 'SUB', 60: 'COMPARE',
    74: 'TEST', 84: 'CLEAR', 92: 'MASK', 103: 'XOR', 109: 'SHL', 115: 'SHR',
}
_GROUPED = {base + n: (name, destination) for base, name in _GROUPS.items()
            for n, destination in enumerate(_DESTINATIONS)}
_CONDITIONS = ('ALWAYS', 'EQUAL', 'BELOW', 'ABOVE', 'BELOW_OR_EQUAL',
               'ABOVE_OR_EQUAL', 'NOT_EQUAL')
_SPECIAL = {55: 'SET_PORT_ATI', 56: 'SET_PORT_PCI', 57: 'SET_PORT_SYSIO',
            58: 'SET_REG_BLOCK', 59: 'SET_FB_BASE', 66: 'SWITCH',
            80: 'DELAY_MS', 81: 'DELAY_US', 82: 'CALL_TABLE', 90: 'NOP',
            91: 'EOT', 98: 'POST_CARD', 99: 'BEEP', 102: 'SET_DATA_BLOCK',
            121: 'DEBUG', 122: 'PROCESS_DS'}
_TABLE_NAMES = dict(enumerate((
    'ASIC_Init',
    'GetDisplaySurfaceSize',
    'ASIC_RegistersInit',
    'VRAM_BlockVenderDetection',
    'DIGxEncoderControl',
    'MemoryControllerInit',
    'EnableCRTCMemReq',
    'MemoryParamAdjust',
    'DVOEncoderControl',
    'GPIOPinControl',
    'SetEngineClock',
    'SetMemoryClock',
    'SetPixelClock',
    'EnableDispPowerGating',
    'ResetMemoryDLL',
    'ResetMemoryDevice',
    'MemoryPLLInit',
    'AdjustDisplayPll',
    'AdjustMemoryController',
    'EnableASIC_StaticPwrMgt',
    'SetUniphyInstance',
    'DAC_LoadDetection',
    'LVTMAEncoderControl',
    'HW_Misc_Operation',
    'DAC1EncoderControl',
    'DAC2EncoderControl',
    'DVOOutputControl',
    'CV1OutputControl',
    'GetConditionalGoldenSetting',
    'SMC_Init',
    'PatchMCSetting',
    'MC_SEQ_Control',
    'Gfx_Harvesting',
    'EnableScaler',
    'BlankCRTC',
    'EnableCRTC',
    'GetPixelClock',
    'EnableVGA_Render',
    'GetSCLKOverMCLKRatio',
    'SetCRTC_Timing',
    'SetCRTC_OverScan',
    'GetSMUClockInfo',
    'SelectCRTC_Source',
    'EnableGraphSurfaces',
    'UpdateCRTC_DoubleBufferRegisters',
    'LUT_AutoFill',
    'SetDCEClock',
    'GetMemoryClock',
    'GetEngineClock',
    'SetCRTC_UsingDTDTiming',
    'ExternalEncoderControl',
    'LVTMAOutputControl',
    'VRAM_BlockDetectionByStrap',
    'MemoryCleanUp',
    'ProcessI2cChannelTransaction',
    'WriteOneByteToHWAssistedI2C',
    'ReadHWAssistedI2CStatus',
    'SpeedFanControl',
    'PowerConnectorDetection',
    'MC_Synchronization',
    'ComputeMemoryEnginePLL',
    'Gfx_Init',
    'VRAM_GetCurrentInfoBlock',
    'DynamicMemorySettings',
    'MemoryTraining',
    'EnableSpreadSpectrumOnPPLL',
    'TMDSAOutputControl',
    'SetVoltage',
    'DAC1OutputControl',
    'ReadEfuseValue',
    'ComputeMemoryClockParam',
    'ClockSource',
    'MemoryDeviceInit',
    'GetDispObjectInfo',
    'DIG1EncoderControl',
    'DIG2EncoderControl',
    'DIG1TransmitterControl',
    'DIG2TransmitterControl',
    'ProcessAuxChannelTransaction',
    'DPEncoderService',
    'GetVoltageInfo',
)))


def decode_instruction(data: bytes, offset: int) -> dict:
    """Decode one instruction; no register state or execution is inferred."""
    if offset < 6 or offset >= len(data):
        raise BiosError('truncated command operand')
    opcode, cursor = data[offset], offset + 1

    def read(size: int) -> int:
        nonlocal cursor
        if cursor + size > len(data):
            raise BiosError('truncated command operand')
        value = int.from_bytes(data[cursor:cursor + size], 'little')
        cursor += size
        return value

    def operand(space: int, alignment: int) -> dict:
        name, size, bits, low = _OPERANDS[space][alignment]
        start = cursor
        return {'space': name, 'value': read(size), 'encoded_offset': start,
                'encoded_size': size, 'bits': bits, 'low': low}

    record = dict(offset=offset, opcode=opcode, operands=[])
    args = record['operands']
    grouped = _GROUPED.get(opcode)
    if grouped is not None or 123 <= opcode <= 126:
        if grouped is not None:
            name, destination = grouped
        else:
            name = 'MUL32' if opcode < 125 else 'DIV32'
            destination = 1 + (opcode - 123) % 2
        attr = read(1)
        alignment = (attr >> 3) & 7
        dst_alignment = (alignment if name in ('CLEAR', 'SHIFT_LEFT', 'SHIFT_RIGHT')
                         else _DST_ALIGN[alignment][attr >> 6])
        args.append(operand(destination, dst_alignment))
        if name == 'MASK':
            args.append(operand(5, alignment))
        if name in ('SHIFT_LEFT', 'SHIFT_RIGHT'):
            args.append(operand(5, 4))
        elif name != 'CLEAR':
            args.append(operand(attr & 7, alignment))
    elif 67 <= opcode <= 73:
        name = 'JUMP'
        record.update(condition=_CONDITIONS[opcode - 67], target=read(2))
    elif opcode in _SPECIAL:
        name = _SPECIAL[opcode]
        if opcode in (55, 58):
            args.append(operand(5, 1))
        elif opcode in (56, 57, 80, 81, 82, 98, 102, 121):
            args.append(operand(5, 4))
            if opcode == 82:
                record['call_table'] = args[0]['value']
        elif opcode in (59, 66):
            attr = read(1)
            alignment = (attr >> 3) & 7
            args.append(operand(attr & 7, alignment))
            if opcode == 66:
                cases = []
                while True:
                    if cursor + 2 > len(data):
                        raise BiosError('unterminated SWITCH cases')
                    if data[cursor:cursor + 2] == b'\x5a\x5a':
                        read(2)
                        break
                    if read(1) != 0x63:
                        raise BiosError('invalid SWITCH case marker')
                    cases.append(dict(value=read(_WIDTH[alignment]), target=read(2)))
                record['cases'] = cases
        elif opcode == 122:
            length = read(2)
            record['payload'] = dict(offset=cursor, size=length)
            read(length)
    else:
        # Linux leaves REPEAT/SAVE_REG/RESTORE_REG unimplemented. Do not guess lengths.
        raise BiosError(f'unsupported opcode {opcode:#04x}')

    record.update(name=name, size=cursor - offset, raw=data[offset:cursor].hex())
    if name == 'EOT':
        successors = []
    elif name == 'JUMP':
        successors = [record['target']]
        if record['condition'] != 'ALWAYS':
            successors.append(cursor)
    elif name == 'SWITCH':
        successors = [case['target'] for case in record['cases']] + [cursor]
    else:
        successors = [cursor]
    record['successors'] = list(dict.fromkeys(successors)) if len(successors) > 1 else successors
    return record


def disassemble_table(data: bytes) -> dict:
    """Follow local control flow from entry; preserve holes and decoding failures."""
    if len(data) < 6 or int.from_bytes(data[:2], 'little') != len(data):
        raise BiosError('invalid command table size')
    # One mark per byte: 0 unclaimed, 1 inside an instruction, 2 its first byte.
    instructions, errors, owners = {}, [], bytearray(len(data))
    pending, visited = [6], set()
    while pending:
        offset = pending.pop()
        if offset in visited:
            continue
        visited.add(offset)
        if offset < 6 or offset >= len(data):
            errors.append(dict(offset=offset, reason='control flow outside command body'))
            continue
        if owners[offset] == 1:
            errors.append(dict(offset=offset, reason='control flow into an instruction operand'))
            continue
        try:
            instruction = decode_instruction(data, offset)
            size = instruction['size']
            if any(owners[offset:offset + size]):
                raise BiosError('overlapping instruction ranges')
        except BiosError as error:
            errors.append(dict(offset=offset, reason=str(error)))
            continue
        instructions[offset] = instruction
        owners[offset:offset + size] = b'\2'.ljust(size, b'\1')
        pending.extend(instruction['successors'])

    uncovered = [dict(offset=run.start(), size=len(run[0]), raw=data[run.start():run.end()].hex())
                 for run in re.compile(b'\0+').finditer(owners, 6)]
    return dict(instructions=[instructions[key] for key in sorted(instructions)],
                errors=errors, uncovered_ranges=uncovered,
                reachable_decode_complete=not errors,
                decoded_bytes=len(owners) - owners.count(0), body_bytes=len(data) - 6)


def disassemble_rom(data: bytes, table_index: int | None = None) -> dict:
    image = Image(data, strict=False)
    tables = {t['index']: t for t in image.tables if t['kind'] == 'command'}
    if table_index is not None:
        image.table('command', table_index)
    invalid = {t['index']: t for t in image.invalid_tables if t['kind'] == 'command'}
    reports = []
    for index, table in tables.items():
        if table_index is not None and table_index != index:
            continue
        raw = image.span(table['offset'], table['size'])
        try:
            report = disassemble_table(raw)
        except BiosError as error:
            report = dict(instructions=[], errors=[dict(offset=0, reason=str(error))],
                          reachable_decode_complete=False)
        report.update(table=table, name=_TABLE_NAMES.get(index, f'command_{index}'))
        from .rom_data import classify_spans
        report['classified_spans'], report['unknown_ranges'] = classify_spans(raw, table, report)
        for instruction in report['instructions']:
            instruction['rom_offset'] = table['offset'] + instruction['offset']
            if 'call_table' in instruction:
                target = instruction['call_table']
                instruction['call_name'] = _TABLE_NAMES.get(target, f'command_{target}')
                instruction['call_present'] = target in tables or target in invalid
                if target in invalid:
                    instruction['call_error'] = invalid[target]['reason']
        reports.append(report)
    return dict(schema='atombios-command-disassembly-v1',
                source_sha256=hashlib.sha256(data).hexdigest(),
                reference='Linux v6.12 amdgpu/atom.c and atom.h',
                analysis='Static local control flow; calls are listed, not executed. '
                         'Both conditional paths are decoded without proving feasibility. '
                         'Register/IO/data-block state is not resolved. '
                         'Framed PROCESS_DS containers are classified separately; payload meaning remains unknown. '
                         'Residual uncovered bytes may be data, padding or unreachable code.',
                tables=reports, invalid_tables=image.invalid_tables, diagnostics=image.diagnostics)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('rom', type=Path)
    parser.add_argument('--table', type=int, help='command directory index (default: all)')
    parser.add_argument('--format', choices=('json', 'text'), default='json')
    args = parser.parse_args()
    try:
        report = disassemble_rom(args.rom.read_bytes(), args.table)
    except (BiosError, OSError) as error:
        parser.error(str(error))
    print(json.dumps(report, indent=2) if args.format == 'json' else format_listing(report))
    return int(bool(report['invalid_tables']) or any(t['errors'] for t in report['tables']))


def format_listing(report: dict) -> str:
    lines = [f"SHA256 {report['source_sha256']}", report['analysis']]
    lines.extend(report.get('diagnostics', []))
    for table in report['tables']:
        lines.append(f"\nTable {table['table']['index']}: {table['name']} "
                     f"at ROM {table['table']['offset']:#x}")
        for instruction in table['instructions']:
            lines.append(f"  +{instruction['offset']:04x} (ROM {instruction['rom_offset']:06x}) "
                         + format_instruction(instruction))
        for error in table['errors']:
            lines.append(f"  ERROR +{error['offset']:#x}: {error['reason']}")
        for span in table.get('classified_spans', []):
            lines.extend('  ' + line for line in describe_span(span))
        for gap in table.get('unknown_ranges', table.get('uncovered_ranges', [])):
            lines.append(f"  UNDECODED +{gap['offset']:#x}, {gap['size']} bytes")
    return '\n'.join(lines)


def format_instruction(instruction: dict) -> str:
    args = []
    for operand in instruction['operands']:
        if operand['space'] == 'IMM':
            args.append(hex(operand['value']))
        else:
            args.append(f"{operand['space']}[{operand['value']:#x}]"
                        f"[{operand['low'] + operand['bits'] - 1}:{operand['low']}]")
    if 'target' in instruction:
        args.append(f"{instruction['condition']} -> +{instruction['target']:#x}")
    if 'cases' in instruction:
        args.extend(f"case {case['value']:#x} -> +{case['target']:#x}"
                    for case in instruction['cases'])
    if 'call_name' in instruction:
        args.append(instruction['call_name'] if instruction['call_present']
                    else 'absent table (Linux skips call)')
    if 'payload' in instruction:
        args.append(f"skip {instruction['payload']['size']} payload bytes")
    return f"{instruction['name']} " + ', '.join(args)


def describe_span(span: dict, *, raw: bool = False) -> list[str]:
    """Describe a classified span in one line, then its instructions if it is code."""
    kind = span['classification']
    where = f"+{span['offset']:#x}, ROM {span['rom_offset']:#x}, {span['size']} bytes"
    if kind == 'patch_stamp':
        return [f"patch stamp {where}: {span['stamp']['tag']} {span['stamp']['date']}"]
    if 'instructions' in span:
        title = 'unreachable code' if kind == 'unreachable_code' else 'code resynchronized after damaged bytes'
        return [f'{title} {where}', *(f"  +{i['offset']:04x} {format_instruction(i)}" for i in span['instructions'])]
    text = f'PROCESS_DS container {where}; structural framing'
    if kind == 'process_ds_tail':
        text += '; its length word holds the table size'
    return [text + ('; payload meaning unknown; alternate entries not excluded: ' + span['raw'] if raw else '')]


if __name__ == '__main__':
    raise SystemExit(main())
