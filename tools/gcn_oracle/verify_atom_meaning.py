"""Check inferred output bits against recorded Linux return-frame snapshots.

This checks conditional output values, not termination, input dependencies,
must-write claims, expressions with unknown bits, or hardware explanations.
"""
import argparse
import copy
import hashlib
import json
from pathlib import Path

from radeation_cli.atombios.decompile import decompile_rom


def check_frame(summary: dict, frame: dict) -> tuple[list[dict], list[dict]]:
    if not summary['has_analyzed_return'] or frame['parameter_count'] < summary['required_ps_dwords']:
        return [], []
    checked, failures = [], []
    for access in summary['accesses']:
        fact = access['output']
        if fact is None or not fact['known_mask']:
            continue
        location = access['location']
        if location.startswith('PS['):
            actual = frame['parameters'][int(location[3:-1])]
        elif location.startswith('ctx.'):
            actual = frame['shared'][location[4:]]
        else:
            continue
        item = dict(location=location, mask=fact['known_mask'], expected=fact['known_value'], actual=actual)
        checked.append(item)
        if actual & fact['known_mask'] != fact['known_value']:
            failures.append(item)
    return checked, failures


def verify(rom: Path, execution_report: dict, profile: dict | str | None = None) -> dict:
    data = rom.read_bytes()
    source_hash = hashlib.sha256(data).hexdigest()
    if source_hash != execution_report['source_sha256']:
        raise ValueError('ROM does not match execution report')
    if execution_report.get('execution_schema') != 'atombios-execution-v1':
        raise ValueError('execution report has no supported state snapshots')
    meaning = decompile_rom(data, explain=True, profile=profile).meaning.to_dict()
    summaries = {s['table_index']: s for s in meaning['functions']}
    checks, frames, incomplete_checks, failures, artifacts = 0, 0, 0, [], {}
    control = None
    for run in execution_report['runs']:
        if run['status'] != 'match':
            continue
        path = Path(run['artifact'])
        raw = path.read_bytes()
        reference = json.loads(raw)['reference']
        if reference['classification'] != 'complete':
            raise ValueError(f'non-complete reference in matching run {run["name"]}')
        artifacts[str(path)] = hashlib.sha256(raw).hexdigest()
        for frame in reference['calls']:
            summary = summaries[frame['table']]
            checked, differences = check_frame(summary, frame)
            checks += len(checked)
            frames += bool(checked)
            if not summary['complete']:
                incomplete_checks += len(checked)
            failures.extend(dict(case=run['name'], call=frame['call'], table=frame['table'], **d)
                            for d in differences)
            if control is None and checked and not differences:
                corrupted = copy.deepcopy(summary)
                location = checked[0]['location']
                fact = next(a['output'] for a in corrupted['accesses'] if a['location'] == location)
                fact['known_value'] ^= fact['known_mask'] & -fact['known_mask']
                _, rejected = check_frame(corrupted, frame)
                control = dict(case=run['name'], call=frame['call'], table=frame['table'],
                               location=location, corrupted_claim_rejected=bool(rejected))
    return dict(schema='atombios-meaning-verification-v1', source_sha256=source_hash, profile=profile,
                meaning_sha256=hashlib.sha256(json.dumps(meaning, sort_keys=True).encode()).hexdigest(),
                checked_frames=frames, checked_output_facts=checks,
                facts_from_incomplete_summaries=incomplete_checks,
                mismatches=failures, negative_control=control, artifacts=artifacts,
                passed=bool(checks) and not failures and bool(control and control['corrupted_claim_rejected']),
                limits=__doc__.strip() + ' Only completed matching mock runs contribute. '
                       'Incomplete summaries contribute only retained output bits with an analyzed return; '
                       'the check does not establish their completeness.')


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('rom', type=Path)
    parser.add_argument('--execution-report', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--profile', choices=('hawaii',))
    args = parser.parse_args()
    report = verify(args.rom, json.loads(args.execution_report.read_text()), args.profile)
    args.output.write_text(json.dumps(report, indent=2) + '\n')
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
