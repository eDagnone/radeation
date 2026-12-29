"""Check static expression bits during IR runs matched to saved Linux executions.

This checks observed values, not unexecuted paths, provenance completeness,
termination, or real hardware behavior. Only completed matching runs count.
"""
import argparse
import hashlib
import json
from pathlib import Path

from radeation_cli.atombios.decompile import decompile_rom
from tools.gcn_oracle.execute_atom_ir import Machine
from tools.gcn_oracle.verify_atom_decompile import difference


def expression_claims(program, meaning):
    facts = {(f['table_index'], e['source'], e['operation_index'], e['role']): e['value']
             for f in meaning['functions'] for e in f['expressions']}
    claims = {}
    for function in program['functions']:
        table = function['table']['index']
        for block in function['blocks']:
            for index, op in enumerate(block['operations']):
                if op['kind'] in ('assign', 'read'):
                    expr, role = op['value'], op['target']['value']
                elif op['kind'] == 'write':
                    expr, role = op['arguments'][-1], op['name'] + '.value'
                else:
                    continue
                key = (table, f't{table}+{op["source"]["table_offset"]:#x}', index, role)
                fact = facts.get(key)
                if fact and fact['known_mask']:
                    claims[id(expr)] = (key, fact)
    return claims


class CheckedMachine(Machine):
    def __init__(self, data, program, meaning, seed=0, inputs=None) -> None:
        super().__init__(data, program, seed, inputs=inputs)
        self.claims = expression_claims(program, meaning)
        self.checked = 0
        self.observed = set()
        self.rom_checked = 0
        self.rom_observed = set()
        self.failures = []
        self.control = None

    def expression(self, expr, local):
        actual = super().expression(expr, local)
        claim = self.claims.get(id(expr))
        if claim is not None:
            key, fact = claim
            mask, expected = fact['known_mask'], fact['known_value']
            self.checked += 1
            self.observed.add(key)
            rom_dependent = bool(fact.get('rom_reads'))
            if rom_dependent:
                self.rom_checked += 1
                self.rom_observed.add(key)
            if actual & mask != expected:
                self.failures.append(dict(claim=key, mask=mask, expected=expected, actual=actual))
            elif self.control is None or (rom_dependent and not self.control['rom_dependent']):
                corrupted = expected ^ (mask & -mask)
                self.control = dict(claim=key, rom_dependent=rom_dependent,
                                    corrupted_claim_rejected=actual & mask != corrupted)
        return actual


def verify(rom, report, profile=None) -> dict:
    data = rom.read_bytes()
    if hashlib.sha256(data).hexdigest() != report['source_sha256']:
        raise ValueError('ROM does not match execution report')
    if report.get('execution_schema') != 'atombios-execution-v1':
        raise ValueError('execution report has no supported state snapshots')
    program = decompile_rom(data, explain=True, profile=profile).to_dict()
    meaning = program['meaning']
    checked, observed, failures, runs, control = 0, set(), [], [], None
    rom_checked, rom_observed = 0, set()
    for run in report['runs']:
        if run['status'] != 'match':
            continue
        path = Path(run['artifact'])
        raw = path.read_bytes()
        reference = json.loads(raw)['reference']
        if reference['classification'] != 'complete':
            raise ValueError('matching run has incomplete reference')
        machine = CheckedMachine(data, program, meaning, run['seed'], run.get('inputs'))
        machine.call(run['table'])
        result = machine.result()
        expected = {key: reference[key] for key in ('writes', 'final', 'calls')}
        diff = difference(expected, result.semantic()) or difference(reference['visits'], result.visits)
        if diff:
            raise ValueError(f'execution differs from saved Linux result: {run["name"]}: {diff}')
        checked += machine.checked
        observed.update(machine.observed)
        rom_checked += machine.rom_checked
        rom_observed.update(machine.rom_observed)
        failures.extend(dict(case=run['name'], **failure) for failure in machine.failures)
        if control is None or (machine.control and machine.control['rom_dependent']):
            control = machine.control
        runs.append(dict(case=run['name'], checked=machine.checked, artifact=str(path),
                         artifact_sha256=hashlib.sha256(raw).hexdigest()))
    return dict(schema='atombios-expression-verification-v1', source_sha256=report['source_sha256'],
                meaning_sha256=hashlib.sha256(json.dumps(meaning, sort_keys=True).encode()).hexdigest(),
                profile=profile, checked_values=checked, distinct_claims=len(observed),
                rom_dependent_values=rom_checked, distinct_rom_dependent_claims=len(rom_observed),
                mismatches=failures, negative_control=control, runs=runs,
                passed=bool(checked) and not failures and bool(control and control['corrupted_claim_rejected']),
                limits=__doc__.strip())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('rom', type=Path)
    parser.add_argument('--execution-report', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--profile', choices=('hawaii',))
    args = parser.parse_args()
    result = verify(args.rom, json.loads(args.execution_report.read_text()), args.profile)
    args.output.write_text(json.dumps(result, indent=2) + '\n')
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
