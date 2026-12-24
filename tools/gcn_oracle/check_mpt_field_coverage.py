#!/usr/bin/env python3
"""Check captured MPT scalar accesses against generated named fields.

This checks the captured accesses only. The manifest retains unresolved
expressions and the original binary/source identities for further research.
No third-party editor binary or BIOS fixture is needed to run the check.
"""
import argparse
import json
from collections.abc import Collection, Iterable, Sequence
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def compare(accesses: Iterable[dict], layout: dict) -> list[dict]:
    results = []
    for access in accesses:
        start, width = access['offset'], access['size']
        containing = [field for field in layout['fields']
                      if field['offset'] <= start
                      and start + width <= field['offset'] + field['size']]
        matched = [field for field in containing
                   if access['encoding'] != 'float32'
                   or field.get('encoding') == 'float32']
        field = matched[0] if matched else None
        status = ('missing' if field is None else
                  'exact' if (start, width) == (field['offset'], field['size']) else 'partial')
        names = [field['name']] if field else []
        if field is None and access['encoding'] != 'float32':
            overlapping = sorted((member for member in layout['fields']
                                  if member['offset'] < start + width
                                  and start < member['offset'] + member['size']),
                                 key=lambda member: member['offset'])
            segments = [(max(start, member['offset']), min(start + width, member['offset'] + member['size']))
                        for member in overlapping]
            contiguous = bool(segments) and segments[0][0] == start and segments[-1][1] == start + width
            contiguous &= all(left[1] == right[0] for left, right in zip(segments, segments[1:]))
            if contiguous:
                status = 'split'
                names = [member['name'] for member in overlapping]
        results.append(dict(access, status=status, fields=names))
    return results


def check(manifest: dict, layouts: Sequence[dict]) -> dict:
    families = {}
    captures = dict(manifest['families'])
    for family, sharing in manifest.get('shared_layouts', {}).items():
        captures[family] = manifest['families'][sharing['capture_family']]
    for family, capture in captures.items():
        layout = next((item for item in layouts if item['family'] == family), None)
        result = compare(capture['accesses'], layout) if layout else []
        if family in manifest.get('shared_layouts', {}):
            source_family = manifest['shared_layouts'][family]['capture_family']
            source = next((item for item in layouts if item['family'] == source_family), None)
            expected = compare(capture['accesses'], source) if source else []
            for actual, original in zip(result, expected):
                def signatures(definition: dict, names: Collection[str]) -> list[tuple[str, int, int, str]]:
                    return [(field['name'], field['offset'], field['size'], field['type'])
                            for field in definition['fields'] if field['name'] in names]
                if signatures(layout, actual['fields']) != signatures(source, original['fields']):
                    actual['status'] = 'missing'
                    actual['reason'] = 'Shared capture does not map to the same compiled members'
        missing_labels = []
        for label in capture['feature_labels']:
            word, bit = divmod(label['bit'], 32)
            name = f'smc_pptable/FeaturesToRun/{word}'
            field = next((field for field in layout['fields'] if field['name'] == name), {}) if layout else {}
            if field.get('bit_names', {}).get(str(bit)) != label['label']:
                missing_labels.append(label)
        families[family] = dict(
            supported=layout is not None,
            unique_spans=len(capture['accesses']),
            captured_accesses=sum(len(item['evidence']) for item in capture['accesses']),
            counts={status: sum(item['status'] == status for item in result)
                    for status in ('exact', 'partial', 'split', 'missing')},
            missing=[item for item in result if item['status'] == 'missing'],
            missing_labels=missing_labels,
            unresolved=capture['unresolved'])
    return dict(scope=manifest['scope'], families=families,
                covered=all(item['supported'] and not item['missing'] and not item['missing_labels']
                            for item in families.values()))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--layouts', type=Path,
                        default=ROOT / 'radeation_cli/powerplay/modern_policy_layouts.json')
    parser.add_argument('--manifest', type=Path, default=HERE / 'mpt_field_manifest.json')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    report = check(json.loads(args.manifest.read_text()),
                   json.loads(args.layouts.read_text())['layouts'])
    if args.output:
        args.output.write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps({family: item['counts'] for family, item in report['families'].items()}, indent=2))
    return 0 if report['covered'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
