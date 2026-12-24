#!/usr/bin/env python3
"""Inventory locked BIOS fields, including nested PowerPlay and unsupported images.

Run from the repository root with python -m tools.audit_readonly --output REPORT.json.
Classification explains current restrictions; it does not certify hardware behavior.
"""
import argparse
from collections import Counter
from collections.abc import Iterable, Iterator
import hashlib
import json
from pathlib import Path

from radeation_cli import engine
from radeation_cli.binary import BiosError


def restriction(field: dict, metadata: dict | None = None) -> tuple[str, str]:
    meta = metadata or field
    name = field['name'].strip()
    reason = field.get('reason') or field.get('unavailable_reason') or meta.get('unsupported_reason')
    if reason:
        return 'documented restriction', reason
    if meta.get('runtime') or 'checksum' in name.lower():
        return 'generated value', 'Computed from the ROM or save configuration; edit its source values instead.'
    if name == 'Core voltage' and field.get('description', '').startswith('Derived'):
        return 'generated value', 'Derived voltage; edit its voltage index or lookup table.'
    if name in ('Voltage type', 'Voltage control ID', 'Controlled by', 'Lookup table for'):
        return 'voltage object discriminator', 'Selects a rail, controller or lookup interpretation; changing it requires rebuilding the voltage object and validating consumers.'
    if name == 'Signature':
        return 'format marker', 'Identifies a multimedia table format; it is not a user setting or an authentication signature.'
    if name.startswith('Multimedia ') and name.endswith('table array'):
        return 'raw alias', 'Whole-table byte view overlaps the signature and named controls; edit supported named fields.'
    if name in ('Memory Type', 'Memory size', 'RAM_CFG'):
        return 'memory geometry', 'Physical memory type/capacity and cached geometry must agree with register initialization and timing layouts; no coordinated writer is implemented.'
    if meta.get('tab') == 'Decompiled':
        return 'unknown operand semantics', 'Instruction storage is known, but its hardware domain or parameter meaning is not established.'
    if meta.get('object_anchor') or meta.get('tab') == 'Displays':
        return 'display graph', 'Record headers, object identities and graph references require coordinated display-table updates.'
    if name == 'Security':
        return 'authentication metadata', 'A signed-status marker does not create or repair a firmware signature.'
    if 'reserved' in name.lower() or name in ('Reserve', 'Padding'):
        return 'reserved storage', 'No independently defined setting; preserve unknown bits.'
    if name in ('RegIndex', 'PreRegDataLength', 'END_OF_REG_DATA_BLOCK'):
        return 'register program structure', 'Selects register targets, operand sequence or termination; scalar edits can reinterpret following data.'
    if (name.endswith(('Offset', 'Size', 'Ver')) or name in
            ('pci_rom_size_in_512', 'NumOfVRAMModule', 'McPhyTileNum', 'McTunningSetId', 'MemoryType')):
        return 'layout discriminator', 'Controls bounds, layout selection or record association; requires a coordinated structural edit.'
    if field.get('group') == 'Memory configuration':
        return 'hardware configuration', 'Memory geometry/type selects timing interpretation; no independent validated reconfiguration writer.'
    if name == 'Vendor ID':
        return 'hardware identity', 'ATI-specific parsing and identity copies require coordinated identity updates.'
    if meta.get('kind') == 'table_status':
        return 'table structure', 'Unavailable or out-of-directory tables cannot be independently enabled through a scalar value.'
    return 'unverified independent setter', 'Native-editor lock retained: no verified independent setter or complete coupling model. Further format evidence is required.'


def policy_fields(document: dict) -> Iterator[dict]:
    policy = document.get('powerplay')
    if not isinstance(policy, dict):
        return
    structural_names = {'StructureSize', 'FormatRevision', 'ContentRevision', 'DataRevision', 'TableRevision',
                        'TableSize', 'FormatID', 'Size', 'RevId', 'NumEntries', 'EntrySize', 'NumStates',
                        'NumDPMLevels', 'StateEntrySize', 'ClockInfoSize', 'NonClockSize', 'NumCustomThermalPolicy'}
    for section, shape in policy['sections'].items():
        records = [('header', shape['header'])] if shape.get('header') else []
        records += [(str(i), record) for i, record in enumerate(shape.get('records', []))]
        for index, record in records:
            for name, entry in record['fields'].items():
                structural = name in structural_names or (section in ('header', 'extended_header') and name.endswith('Offset') and name != 'UlvVoltageOffset')
                reason = ('Layout metadata requires a structural PowerPlay operation.' if structural else
                          'Reserved storage has no defined independent setting.' if name.startswith(('Reserved', 'Padding')) else
                          'SCLK voltage-index editing lacks a validated lookup/rail update contract.' if section == 'sclk_dependency' and name == 'VddInd' else None)
                if reason:
                    yield dict(entry, path=f'pp/{section}/{index}/{name}', name=name, editable=False, reason=reason)


def audit(paths: Iterable[Path], *, verify_roundtrip: bool = False) -> dict:
    results = []
    for path in paths:
        result = dict(rom=path.name)
        try:
            data = path.read_bytes()
            result['sha256'] = hashlib.sha256(data).hexdigest()
            document = engine.export_document(data)
            if verify_roundtrip:
                try:
                    result['unchanged_roundtrip'] = engine.import_document(document) == data
                except (BiosError, ValueError, IndexError, KeyError) as error:
                    result.update(unchanged_roundtrip=False, roundtrip_error=f'{type(error).__name__}: {error}')
            schema = engine.schema_for(data) if document['format'] == 'atombios-json' else None
            metadata = {str(field['path']): raw for field, raw in zip(document['fields'], schema['fields'])} if schema else {}
            fields = [*document['fields'], *policy_fields(document)]
            rows = []
            for field in fields:
                if field['editable']:
                    continue
                category, reason = restriction(field, metadata.get(str(field['path'])))
                rows.append(dict(path=field['path'], name=field['name'], editable=field['editable'],
                                 category=category, reason=reason,
                                 offset=field.get('offset', metadata.get(str(field['path']), {}).get('offset')),
                                 description=field.get('description', ''),
                                 source=field.get('source', metadata.get(str(field['path']), {}).get('anchor'))))
            result.update(format=document['format'], fields=rows,
                          locked=len(rows))
        except (BiosError, ValueError, IndexError, KeyError) as error:
            result['error'] = f'{type(error).__name__}: {error}'
        results.append(result)
        print(path.name, result.get('error', f"{result.get('locked')} locked"), flush=True)
    return dict(scope='Every supplied file; flat fields and Qt-locked legacy PowerPlay fields. No hardware or signature verification.',
                summary=dict(files=len(results), decoded=sum('fields' in r for r in results),
                             locked=sum(r.get('locked', 0) for r in results),
                             categories=dict(Counter(f['category'] for r in results for f in r.get('fields', [])))),
                bioses=results)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--bios-dir', type=Path, default=Path('bios'))
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--verify-roundtrip', action='store_true')
    args = parser.parse_args()
    report = audit(sorted(p for p in args.bios_dir.iterdir() if p.is_file()),
                   verify_roundtrip=args.verify_roundtrip)
    args.output.write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report['summary'], indent=2))
    return int(any(item.get('unchanged_roundtrip') is False for item in report['bioses']))


if __name__ == '__main__':
    raise SystemExit(main())
