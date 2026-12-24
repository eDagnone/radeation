"""Run the tests of `python -m unittest discover -s tests` in parallel, one process per module."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import unittest

TESTS = Path(__file__).resolve().parent
SECONDS = TESTS / '__pycache__/seconds.json'  # Durations of earlier runs, to start the slowest first.


def modules(suite: unittest.TestSuite) -> set[str]:
    """Return the modules of a discovered suite, including those that cannot be imported. Report skipped ones."""
    found = set()
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            found |= modules(test)
        elif type(test).__name__ == 'ModuleSkipped':
            print('Skipped', test.id().removeprefix('unittest.loader.ModuleSkipped.'))
        else:
            failed = test.id().removeprefix('unittest.loader._FailedTest.')
            found.add(failed if failed != test.id() else type(test).__module__)
    return found


def run(name: str) -> tuple[float, int, str]:
    """Run one module, class or method. Return its duration, number of tests and output if it failed."""
    started = time.monotonic()
    path = os.pathsep.join(filter(None, (str(TESTS), os.environ.get('PYTHONPATH'))))
    result = subprocess.run([sys.executable, '-m', 'unittest', name], cwd=TESTS.parent, text=True, errors='replace',
                            env=dict(os.environ, PYTHONPATH=path), stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    ran = re.findall(r'^Ran (\d+) tests? in', result.stdout, re.MULTILINE)
    passed = ran and result.returncode == 0
    return (time.monotonic() - started, int(ran[-1]) if ran else 0,
            '' if passed else f'{result.stdout}\n{name} ended with exit code {result.returncode}\n')


def main() -> int:
    parser = argparse.ArgumentParser(prog='python -m tests', description=__doc__)
    parser.add_argument('names', nargs='*', help='modules, classes or methods, such as test_rabit (default: all)')
    parser.add_argument('-j', '--jobs', type=int, default=os.cpu_count(), help='number of processes')
    args = parser.parse_args()
    started = time.monotonic()
    names = args.names or sorted(modules(unittest.defaultTestLoader.discover(str(TESTS))))
    seconds = json.loads(SECONDS.read_text()) if SECONDS.exists() else {}
    names.sort(key=lambda name: seconds.get(name, float('inf')), reverse=True)
    total, failed = 0, []
    with ThreadPoolExecutor(args.jobs) as pool:
        jobs = {pool.submit(run, name): name for name in names}
        for job in as_completed(jobs):
            seconds[jobs[job]], count, output = job.result()
            total += count
            if output:
                failed.append(jobs[job])
                print(output, flush=True)
    SECONDS.parent.mkdir(exist_ok=True)
    SECONDS.write_text(json.dumps(seconds))
    print(f'Ran {total} tests in {time.monotonic() - started:.1f} s. Failed: {", ".join(failed) or "none"}')
    return bool(failed)


if __name__ == '__main__':
    sys.exit(main())
