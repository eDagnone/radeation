#!/usr/bin/env python3
"""Replay captured reference results against the Python document API."""
import argparse
import gzip
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from radeation_cli.powerplay.legacy.binary import PowerPlayError
from radeation_cli.powerplay.legacy.document import read_document, write_table

VECTORS = ROOT / 'tests/powerplay/reference/edits/vectors.json.gz'


def compare_case(raw: bytes, case: dict) -> str | None:
    try:
        actual = write_table(raw, case['document'])
    except PowerPlayError as error:
        return None if 'expected_error' in case else f'Python rejected expected output: {error}'
    if 'expected_error' in case:
        return 'Python accepted an edit rejected by expected: ' + case['expected_error']
    expected = bytes.fromhex(case['expected_hex'])
    if actual == expected:
        return None
    first = next((i for i, (a, b) in enumerate(zip(actual, expected)) if a != b), min(len(actual), len(expected)))
    return f'binary mismatch at {first}, Python length {len(actual)}, expected length {len(expected)}'


def compare_source(raw: bytes, expected: dict) -> str | None:
    try:
        actual = read_document(raw)
    except PowerPlayError as error:
        return None if 'expected_error' in expected else f'Python rejected expected document: {error}'
    if 'expected_error' in expected:
        return 'Python read a source rejected by expected: ' + expected['expected_error']
    if actual != expected['document']:
        return 'expected and Python document metadata differ'
    return None


def verify(payload: dict) -> list[dict[str, str]]:
    failures = []
    for source, expected in payload['source_documents'].items():
        error = compare_source(bytes.fromhex(payload['sources'][source]), expected)
        if error:
            failures.append({'source': source, 'name': 'read-document', 'error': error})
    for case in payload['cases']:
        error = compare_case(bytes.fromhex(payload['sources'][case['source']]), case)
        if error:
            failures.append({'source': case['source'], 'name': case['name'], 'error': error})
    return failures


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    payload = json.loads(gzip.decompress(VECTORS.read_bytes()))
    failures = verify(payload)
    print(json.dumps({'sources': len(payload['sources']), 'cases': len(payload['cases']), 'accepted': sum('expected_hex' in case for case in payload['cases']), 'mismatches': failures}, indent=2))
    raise SystemExit(bool(failures))


if __name__ == '__main__':
    main()
