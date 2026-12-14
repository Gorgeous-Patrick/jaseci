"""Serial, source-bound full Jac Off / Base+wait / Adaptive+wait study."""
import argparse
import hashlib
import json
import subprocess
import sys
import time
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--plan', type=Path, required=True)
    args = parser.parse_args()
    plan = json.loads(args.plan.read_text())
    assert plan['native_ready'] and plan['study'] == HERE.name, 'Native readiness requires finalized resource policy and capacity receipt'
    assert plan['resources'], 'No prospective resource policy bound'
    source_ref = plan['source_manifest']
    assert hashlib.sha256(Path(source_ref['path']).read_bytes()).hexdigest() == source_ref['sha256']
    sources = json.loads(Path(source_ref['path']).read_text())['files']

    def verify():
        for row in sources:
            assert hashlib.sha256(Path(row['path']).read_bytes()).hexdigest() == row['sha256'], row['path']

    out = Path(plan['output'])
    out.mkdir(parents=True, exist_ok=False)
    index = dict(started=time.time(), plan=str(args.plan.resolve()), planned_cases=plan['cases'],
                 planned_cells={stage: plan[stage]['cells'] for stage in ('pilot', 'main')}, rows=[], passed=False)
    path = out / 'suite-index.json'

    def save():
        path.write_text(json.dumps(index, indent=2) + '\n')

    try:
        for case in plan['cases']:
            task = out / case['app']
            for stage in ('prepare', 'pilot', 'main'):
                verify()
                argv = [sys.executable, '-B', str(HERE / 'experiment.py'), stage, '--task', str(task),
                        '--study-plan', str(args.plan.resolve())]
                if stage == 'prepare':
                    argv += ['--case', case['case_id'], '--runtime-plan', plan['runtime_plan']['path']]
                row = dict(app=case['app'], stage=stage, argv=argv, started=time.time(), status='running')
                index['rows'].append(row)
                save()
                logpath = out / (case['app'] + '-' + stage + '.log')
                with logpath.open('x') as log:
                    proc = subprocess.Popen(argv, stdout=log, stderr=subprocess.STDOUT)
                    row.update(pid=proc.pid, log=str(logpath))
                    save()
                    code = proc.wait()
                row.update(exit_code=code, finished=time.time(), status='passed' if code == 0 else 'failed')
                save()
                print(json.dumps(dict(app=case['app'], stage=stage, exit_code=code)), flush=True)
                if code:
                    raise RuntimeError('Failed stage preserved: ' + case['app'] + '/' + stage)
                if stage != 'prepare':
                    stage_index = task / stage / 'index.json'
                    accepted = json.loads(stage_index.read_text())
                    assert accepted['passed'] and accepted['source_after_passed']
                    repeats = plan[stage]['repeats']
                    expected = {(rep, arm) for rep in range(repeats) for arm in plan['arms']}
                    actual = {(r['cell']['repeat'], r['cell']['arm']) for r in accepted['rows']}
                    assert actual == expected and len(accepted['rows']) == len(expected)
                    declared = plan[stage]
                    for entry in accepted['rows']:
                        assert entry['passed'] and entry['archive_receipt']['passed']
                        receipt = entry['archive_receipt']['status']
                        raw = Path(receipt['path']).read_bytes()
                        assert hashlib.sha256(raw).hexdigest() == receipt['sha256']
                        status = json.loads(raw)
                        assert status['passed']
                        for phase in ('cold', 'warmup', 'evaluation'):
                            assert status['phases'].get(phase, {'workflows': 0, 'business_requests': 0})['workflows'] == declared[phase]
                            assert status['phases'].get(phase, {'workflows': 0, 'business_requests': 0})['business_requests'] == declared[phase] * case['operations']
                    row['accepted_index'] = dict(path=str(stage_index), sha256=hashlib.sha256(stage_index.read_bytes()).hexdigest())
                    save()
        index['passed'] = True
    except BaseException as error:
        index.update(error=str(error), traceback=traceback.format_exc())
        raise
    finally:
        index['finished'] = time.time()
        source_error = None
        try:
            verify()
            index['source_after_passed'] = True
        except Exception as error:
            index.update(source_after_passed=False, source_error=str(error), passed=False)
            source_error = error
        save()
        if source_error is not None:
            raise RuntimeError('Final frozen-source verification failed; preserved index') from source_error


if __name__ == '__main__':
    main()
