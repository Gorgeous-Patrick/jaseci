"""Run only after completed-cell-index and stop/source verification have passed."""
import argparse
import hashlib
import json
from pathlib import Path
import shlex
import subprocess
import time

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]


def ref(path):
    path = Path(path).resolve()
    return dict(path=str(path), sha256=hashlib.sha256(path.read_bytes()).hexdigest())


def checked(reference):
    raw = Path(reference['path']).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == reference['sha256']
    if 'bytes' in reference:
        assert len(raw) == reference['bytes']
    return json.loads(raw)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--index', type=Path, required=True)
    parser.add_argument('--verification', type=Path, required=True)
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--sql-shapes', action='store_true', help='Use the accepted wire-shape reducer after stop; separate output from summary analysis')
    args = parser.parse_args()
    verification = json.loads(args.verification.read_text())
    assert verification['passed'] and verification['all_sources_unchanged']
    assert verification['all_owned_children_exit0']
    assert all(r['state']['pg_status'] == 3 and not r['state']['pidfile_exists'] for r in verification['owners'])
    assert verification['cell_index'] == ref(args.index) and verification['plan'] == ref(args.plan)
    plan = checked(verification['plan'])
    index = checked(verification['cell_index'])
    assert index['passed'] and len(index['cells']) == sum(plan[stage]['cells'] for stage in ('pilot', 'main'))
    cases = {c['app']: c for c in plan['cases']}
    assert len(cases) == len(plan['cases']) and set(plan['arms']) == {'jac-off', 'jac-base-wait', 'jac-adaptive-wait'}
    expected = {(app, stage, rep, arm) for app in cases for stage in ('pilot', 'main')
                for rep in range(plan[stage]['repeats']) for arm in plan['arms']}
    actual = {(r['app'], r['stage'], r['cell']['repeat'], r['cell']['arm']) for r in index['cells']}
    assert actual == expected and len(index['cells']) == len(expected)
    selected = []
    for row in index['cells']:
        if args.sql_shapes and row['stage'] != 'main':
            continue
        assert row['cell']['case_id'] == cases[row['app']]['case_id']
        mapping = checked(row['member_map'])
        status = checked(row['status'])
        # Bind the exact pre-release journal bytes; verify_capture checks its content.
        assert ref(row['journal']['path'])['sha256'] == row['journal']['sha256']
        assert status['passed'] and status['cell'] == row['cell']
        assert status['summary_archive'] == row['summary_archive']
        member = next(m for m in mapping['members'] if m['member'] == 'summary.json')
        assert all(row['summary_archive'][key] == member[key] for key in ('member', 'sha256', 'bytes'))
        for phase in ('cold', 'warmup', 'evaluation'):
            assert status['phases'][phase]['workflows'] == plan[row['stage']][phase]
            assert status['phases'][phase]['business_requests'] == plan[row['stage']][phase] * cases[row['app']]['operations']
        spec = {k: row[k] for k in ('app', 'stage', 'cell', 'summary_archive')}
        if args.sql_shapes:
            spec['wire_members'] = [m for m in mapping['members']
                if m['member'].startswith('live-wire-2-') and m['member'].endswith(('.api.jsonl', '.batch.jsonl'))]
        selected.append(spec)
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output / 'input-specs.json').write_text(json.dumps(selected, indent=2) + '\n')
    code_path = (ROOT / 'reproduction/visitweave-cyclic-figures-20261213/exchanges/extract_remote.py'
                 if args.sql_shapes else HERE / 'extract_remote.py')
    code = code_path.read_text()
    result_path = args.output / ('exchanges.jsonl' if args.sql_shapes else 'cells.jsonl')
    ssh = ['ssh', '-T', '-o', 'HostName=141.212.48.139', '-o', 'HostKeyAlias=clarity1.eecs.umich.edu',
           '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15',
           '-o', 'StrictHostKeyChecking=yes', '-o', 'UserKnownHostsFile=' + str(ROOT / 'project-notes/measurements/ttg-deep-remote-20261202/known_hosts'),
           'baichuan@clarity1.eecs.umich.edu']
    with result_path.open('x') as out, (args.output / 'stderr.log').open('x') as err:
        proc = subprocess.Popen(ssh + [shlex.join(['python3', '-c', code])], stdin=subprocess.PIPE,
                                stdout=out, stderr=err, text=True)
        (args.output / 'start.json').write_text(json.dumps(dict(pid=proc.pid, started=time.time(),
            index=ref(args.index), verification=ref(args.verification), plan=ref(args.plan),
            extractor=ref(code_path), launcher=ref(__file__)), indent=2) + '\n')
        try:
            proc.communicate(json.dumps(selected), timeout=7200)
        except BaseException:
            proc.kill(); proc.wait(); raise
        assert proc.returncode == 0, 'Read preserved stderr.log'
    with result_path.open() as stream:
        assert sum(1 for _ in stream) == len(selected)
    (args.output / 'completed.json').write_text(json.dumps(dict(passed=True, cells=len(selected),
        reduced=ref(result_path), plan=ref(args.plan), index=ref(args.index),
        verification=ref(args.verification), finished=time.time()), indent=2) + '\n')


if __name__ == '__main__':
    main()
