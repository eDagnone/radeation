"""Decode audited ROM descriptors and emit deterministic differential test cases.

Example: python -m tools.gcn_oracle.generate_atom_descriptor_cases ROM \
    --report descriptors.json --cases descriptor-cases.json
"""
import argparse
import json
from pathlib import Path

from radeation_cli.atombios.descriptors import DescriptorReport, decode_descriptors
from radeation_cli.atombios.capabilities import supported, require


MOCK_ASSUMPTIONS = [
    'Hardware reads use deterministic synthetic callbacks; no physical-hardware support is claimed.',
    'A read override repeats its last value; unspecified reads retain the baseline deterministic mock.',
    'Linux public entry resets shared execution context; caller bytecode establishes descriptor context.',
]


def generate_cases(report: DescriptorReport):
    cases = []
    def add(name, table, reason, inputs, evidence, path=None, offset=None, boundary: bool = False) -> None:
        needs = {30:('table30-transport',), 0:('table30-transport', 'root-transport'),
                 27:('profiling',), 69:('efuse-shifts',), 47:('signed-mask-shift',)}
        for name_required in needs.get(table, ()):
            require(report, name_required)
        case = dict(name=name, table=table, seed=0, reason=reason, inputs=inputs,
                    assumptions=MOCK_ASSUMPTIONS, decoder_evidence=evidence,
                    source_sha256=report.source_sha256, boundary_negative=boundary,
                    target_path=path or [table])
        if offset is not None:
            case['target_offset'] = offset
        cases.append(case)

    def reads(*pairs) -> list[dict]:
        return [dict(domain='MMIO', address=address, values=[value]) for address, value in pairs]

    modules = [d for d in report.descriptors if d.kind == 'vram-module']
    profiles = [d for d in report.descriptors if d.kind == 'profiling-record']
    for descriptor in modules:
        ordinal = descriptor.fields['ordinal']
        for root, path in ((30, [30, 18]), (0, [0, 5, 30, 18])):
            if not supported(report, 'table30-transport') or root == 0 and not supported(report, 'root-transport'):
                continue
            add(f'module-{ordinal}-caller-{root}', root,
                'Every schema-declared module ordinal through the real descriptor-setting caller; require register-programming entry, not pointer query.',
                dict(reads=reads((0x5cd, ordinal << 16), (0xaf0, 0))),
                [descriptor.id, 'vram-header', 'memory-adjust'], path, 0x6a)
    for ordinal in sorted({len(modules), 255}) if supported(report, 'table30-transport') else ():
        add(f'module-invalid-{ordinal}', 30, 'First ordinal beyond module count or maximum selector byte.',
            dict(reads=reads((0x5cd, ordinal << 16), (0xaf0, 0))), ['vram-header'], boundary=True)
    for descriptor in profiles if supported(report, 'profiling') else ():
        require(report, 'profiling')
        selector = descriptor.fields['selector']
        add(f'profile-selector-{selector}', 27,
            'Every header-declared profiling selector; zero synthetic efuse response also exercises the selector0/1 special requests.',
            dict(parameters={'0': selector}, reads=reads((0x83, 0))), [descriptor.id], [27, 69])
        add(f'profile-packed-{selector}', 69, 'Execute the packed request encoded in this profiling record.',
            dict(parameters={'0': descriptor.fields['packed_request']},
                 reads=reads((0x83, 0x12345678))), [descriptor.id])
    for selector in (len(profiles), 65535) if supported(report, 'profiling') else ():
        add(f'profile-invalid-{selector}', 27, 'First selector outside the five-record schema or maximum low16 selector.',
            dict(parameters={'0': selector}, reads=reads((0x83, 0))), ['profile-header'], boundary=True)
    for shift in range(31) if supported(report, 'signed-mask-shift') else ():
        add(f'signed-mask-{shift}', 47, 'Every shift count with defined Linux signed mask construction.',
            dict(reads=reads((0xaf0, shift))), ['signed-mask-shift'])
    for shift in (31, 32, 255) if supported(report, 'signed-mask-shift') else ():
        add(f'signed-mask-invalid-{shift}', 47, 'Signed sign-bit overflow or out-of-width shift remains a reference undefined-behavior case.',
            dict(reads=reads((0xaf0, shift))), ['signed-mask-shift'], boundary=True)
    for lsb, length, negative in ((31, 1, False), (0, 31, True), (0, 32, False),
                                  (0, 33, True), (32, 8, True), (24, 16, False)):
        if not supported(report, 'efuse-shifts'):
            continue
        add(f'efuse-boundary-{lsb}-{length}', 69, 'Packed request shift/width boundary, including crossing dword and signed-mask behavior.',
            dict(parameters={'0': (length << 24) | (lsb << 16)},
                 reads=[dict(domain='MMIO', address=0x83, values=[0x12345678, 0xabcdef01])]),
            ['efuse-shifts'], boundary=negative)
    return cases


def retained_failures(investigation) -> list[dict]:
    """Keep the original observations as separate requests with original inputs."""
    return [dict(name=f'original-t{row["table"]}-s{row["seed"]}', table=row['table'], seed=row['seed'],
                 inputs=row.get('inputs', {}), original_failure=True,
                 original_reference_classification=row['classification'],
                 reason='Unchanged original inconclusive input; successful alternative cases do not replace it.')
            for row in investigation['original_failures']]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('rom', type=Path)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--cases', type=Path, required=True)
    parser.add_argument('--original-failures', type=Path)
    args = parser.parse_args()
    report = decode_descriptors(args.rom.read_bytes())
    cases = generate_cases(report)
    if args.original_failures:
        cases += retained_failures(json.loads(args.original_failures.read_text()))
    args.report.write_text(json.dumps(report.to_dict(), indent=2) + '\n')
    args.cases.write_text(json.dumps(dict(schema='atombios-descriptor-cases-v1',
        source_sha256=report.source_sha256, applicability=report.applicability, cases=cases), indent=2) + '\n')
    return 0 if cases else 2


if __name__ == '__main__':
    raise SystemExit(main())
