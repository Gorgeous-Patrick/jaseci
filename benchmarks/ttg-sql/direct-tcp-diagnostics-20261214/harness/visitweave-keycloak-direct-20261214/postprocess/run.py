"""After capture stops: independent lifecycle/receipt audit, reduction, analysis.

The entry point launches only these offline/read-only postprocessors; it never
starts PostgreSQL, an application, a compiler, or the native experiment runner.
"""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

HERE = Path(__file__).resolve().parent


def ref(path):
    path = Path(path).resolve()
    return dict(path=str(path), sha256=hashlib.sha256(path.read_bytes()).hexdigest())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--render', action='store_true')
    args = parser.parse_args()
    plan_path = args.plan.resolve()
    plan = json.loads(plan_path.read_text())
    assert plan['study'] == HERE.parent.name
    suite_path = Path(plan['output']) / 'suite-index.json'
    suite = json.loads(suite_path.read_text())
    assert suite['passed'] and suite['source_after_passed'] and suite['finished'] <= time.time()
    assert all(row['status'] == 'passed' and row['exit_code'] == 0 for row in suite['rows'])
    output = args.output.resolve()
    assert not output.is_relative_to(Path(plan['output']).resolve()), 'Keep capture results unchanged'
    assert not output.is_relative_to(HERE), 'Keep postprocess source separate from outputs'
    output.mkdir(parents=True, exist_ok=False)
    sources = [ref(p) for p in sorted(HERE.glob('*.py'))]
    commands = [
        ('owners', [str(HERE / 'check_stopped_owners.py'), '--plan', str(plan_path),
                    '--output', str(output / 'owner-status.json')]),
        ('verify', [str(HERE / 'verify_capture.py'), '--plan', str(plan_path),
                    '--owner-status', str(output / 'owner-status.json'),
                    '--index-output', str(output / 'completed-cell-index.json'),
                    '--verification-output', str(output / 'verification.json')]),
        ('extract', [str(HERE / 'extract.py'), '--plan', str(plan_path),
                     '--index', str(output / 'completed-cell-index.json'),
                     '--verification', str(output / 'verification.json'),
                     '--output', str(output / 'extracted')]),
        ('analyze', [str(HERE / 'analyze.py'), '--plan', str(plan_path),
                     '--extracted', str(output / 'extracted'), '--output', str(output / 'analysis')]
                    + (['--render'] if args.render else [])),
    ]
    receipt = dict(passed=False, started=time.time(), plan=ref(plan_path), suite=ref(suite_path),
                   sources=sources, rows=[])
    try:
        for name, argv in commands:
            row = dict(step=name, argv=[sys.executable, '-B'] + argv, started=time.time())
            receipt['rows'].append(row)
            with (output / (name + '.log')).open('x') as log:
                process = subprocess.Popen(row['argv'], stdout=log, stderr=subprocess.STDOUT)
                row['pid'] = process.pid
                row['exit_code'] = process.wait()
            row['finished'] = time.time()
            assert row['exit_code'] == 0, 'Failed step preserved: ' + name
        assert sources == [ref(p) for p in sorted(HERE.glob('*.py'))]
        receipt.update(passed=True, sources_unchanged=True,
                       verification=ref(output / 'verification.json'),
                       analysis=ref(output / 'analysis/manifest.json'))
    finally:
        receipt['finished'] = time.time()
        (output / 'pipeline.json').write_text(json.dumps(receipt, indent=2) + '\n')
    print(json.dumps(dict(passed=True, output=str(output), verification=receipt['verification'],
                          performance=ref(output / 'analysis/performance.json'))))


if __name__ == '__main__':
    main()
