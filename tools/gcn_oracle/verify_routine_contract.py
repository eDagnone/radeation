"""Check a declared routine query against three independent execution traces."""
from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from radeation_cli.atombios.decompile import decompile_rom
from radeation_cli.atombios.routine_summary import SummaryLimits, expression_value, render_summary, summarize_routine
from tools.gcn_oracle.verify_atom_decompile import difference, execute, execution_difference, run_binary
from tools.gcn_oracle.verify_ir_summaries import compare_prediction, entry_bindings, predict, raw_observations


def verify(rom, query, oracle, compiled) -> tuple:
    data = rom.read_bytes()
    program = decompile_rom(data)
    constraints = {(r['domain'], r['address']): (r['mask'], r['value']) for r in query.get('read_constraints', [])}
    if len(constraints) != len(query.get('read_constraints', [])):
        raise ValueError('duplicate physical read constraint')
    summary = summarize_routine(program, data, query['table'],
        entry_parameters={int(k): v for k, v in query.get('parameters', {}).items()},
        entry_context=query.get('context', {}), read_constraints=constraints,
        limits=SummaryLimits(**query.get('limits', {})))
    runs = []
    for case in query['cases']:
        seed, inputs = case.get('seed', 0), case.get('inputs', {})
        results = {'IR': execute(data, program.to_dict(), query['table'], seed, inputs)}
        results['Linux'] = run_binary(oracle, rom, query['table'], seed, inputs)[0]
        results['compiled'] = run_binary(compiled, rom, query['table'], seed, inputs)[0]
        expected = case.get('expected', 'complete')
        if expected not in ('complete', 'truncated'):
            raise ValueError('expected must be complete or truncated')
        predictions = {}
        bindings = entry_bindings(inputs, seed)
        entry_satisfied = (all(expression_value(v, bindings) == bindings[f'entry.PS[{i}]']
                               for i, v in summary.entry_parameters) and
                           all(expression_value(v, bindings) == bindings['entry.ctx.' + k]
                               for k, v in summary.entry_context))
        for label, result in results.items():
            row = dict(case=case['name'], executor=label, expected=expected,
                       classification=result.classification, reads=len(result.physical_reads),
                       completed=result.final is not None and result.error is None)
            row['assumptions_satisfied'] = entry_satisfied and all(
                read['value'] & mask == value
                for read in result.physical_reads
                for domain, address, mask, value in summary.read_constraints
                if read['domain'] == domain and read['address'] == address)
            comparison = execution_difference(results['Linux'], result, require_reads=True)
            visits = difference(results['Linux'].visits, result.visits, 'visits')
            try:
                prediction = predict(summary, raw_observations(result), bindings)
            except (ValueError, KeyError) as error:
                row['prediction_error'] = str(error)
                row['passed'] = (expected == 'truncated' and result.classification == 'truncated'
                                 and not row['completed'] and comparison is None and visits is None)
            else:
                predictions[label] = prediction
                row['prediction_difference'] = compare_prediction(prediction, result)
                row['passed'] = (expected == 'complete' and row['completed'] and
                                 row['prediction_difference'] is None and comparison is None and visits is None)
            row['executor_difference'], row['visit_difference'] = comparison, visits
            row['passed'] = row['passed'] and row['assumptions_satisfied']
            runs.append(row)
        if expected == 'complete':
            for row in runs[-3:]:
                row['independent_prediction_equal'] = (len(predictions) == 3 and
                    predictions[row['executor']] == predictions['Linux'])
                row['passed'] = row['passed'] and row['independent_prediction_equal']
    report = dict(schema='atombios-routine-contract-verification-v1',
                  source_sha256=sha256(data).hexdigest(), query=query,
                  oracle_sha256=sha256(oracle.read_bytes()).hexdigest(),
                  compiled_sha256=sha256(compiled.read_bytes()).hexdigest(),
                  returning_paths=len(summary.returning_paths),
                  residuals=dict(Counter(p.reason for p in summary.incomplete_paths)),
                  runs=runs, passed=bool(runs) and all(r['passed'] for r in runs),
                  scope='Conditional static predictions bound only to entry facts and each executor\'s own physical reads. Truncated prefixes are not completed verification; no physical GPU claim.')
    return report, summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('rom', type=Path)
    parser.add_argument('--query', type=Path, required=True)
    parser.add_argument('--oracle', type=Path, required=True)
    parser.add_argument('--compiled', type=Path, required=True)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--text', type=Path)
    args = parser.parse_args()
    report, summary = verify(args.rom, json.loads(args.query.read_text()), args.oracle, args.compiled)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2) + '\n')
    if args.text:
        args.text.parent.mkdir(parents=True, exist_ok=True)
        args.text.write_text(render_summary(summary) + '\n')
    print(json.dumps(dict(passed=report['passed'], comparisons=len(report['runs']), residuals=report['residuals'])))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
