"""Bind current sources; --native-ready adds fresh capacity checks, never an app launch."""
import argparse
import datetime
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
STUDY = HERE.name
ARMS = ['jac-off', 'jac-base-wait', 'jac-adaptive-wait']


def ref(path):
    path = Path(path).resolve()
    return dict(path=str(path), sha256=hashlib.sha256(path.read_bytes()).hexdigest())


def checked(row):
    assert ref(row['path']) == row, row['path']
    return Path(row['path'])


def phase(cases, repeats, cold, warmup, evaluation):
    processes = len(ARMS) * repeats
    workflows = cold + warmup + evaluation
    return dict(cells=len(cases) * processes,
                workflows=len(cases) * processes * workflows,
                http=sum(c['operations'] for c in cases) * processes * workflows,
                repeats=repeats, cold=cold, warmup=warmup, evaluation=evaluation)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--runtime-plan', type=Path, required=True,
                        help='Current frozen runtime with accepted observer template schema')
    parser.add_argument('--cases', type=Path, default=HERE / 'cases.json')
    parser.add_argument('--only-case', help='Declared isolated sanity subset; never pooled as full-study samples')
    parser.add_argument('--short', action='store_true', help='Three evaluation workflows for the isolated new-app sanity stage')
    parser.add_argument('--native-ready', action='store_true')
    parser.add_argument('--evidence', type=Path, action='append', default=[],
                        help='Optional current alias/cycle correctness receipts to bind')
    args = parser.parse_args()
    out = args.output.resolve()
    base = ROOT / 'project-notes/measurements' / STUDY
    assert out.is_relative_to(base) and not out.exists()
    runtime_path = args.runtime_plan.resolve()
    runtime = json.loads(runtime_path.read_text())
    for key in ('environment', 'source_freeze', 'sources', 'visitweave_commit',
                'runtime_diff', 'launch_argv', 'python_paths', 'observer_installers',
                'control_module', 'metrics_source'):
        assert key in runtime, key
    assert Path(runtime['environment']['TTG_RUNTIME_SOURCE']).is_dir()
    files = {runtime_path, args.cases.resolve(), checked(runtime['source_freeze']),
             checked(runtime['sources'])}
    freeze = json.loads(Path(runtime['source_freeze']['path']).read_text())
    assert freeze['files']
    for row in freeze['files']:
        files.update(checked(row[key]) for key in ('live', 'snapshot'))
    # The runtime plan supplies the transitive historical observer/helper closure.
    # Its entries must have current hashes; an unchanged old plan cannot silently
    # select stale compiler/runtime bytes.
    for row in json.loads(Path(runtime['sources']['path']).read_text())['files']:
        files.add(checked(row.get('actual', row)))
    files.update(p.resolve() for p in args.evidence)
    for directory in (HERE, ROOT / 'jaseci_external_tools/deep_visit_suite',
                      ROOT / 'jaseci_external_tools/daytrader_visit_suite',
                      ROOT / 'jaseci_external_tools/conditional_business_suite'):
        files.update(p for p in directory.rglob('*') if p.is_file()
                     and p.suffix in ('.py', '.jac', '.json', '.js', '.md')
                     and '__pycache__' not in p.parts and 'node_modules' not in p.parts)
    first = ROOT / 'reproduction/visitweave-reformulator-20261211'
    files.update(first / name for name in ('experiment.py', 'jac_side.py'))
    files.update(ROOT / 'JDrive' / name for name in ('server.jac', 'server.impl.jac'))
    cases = json.loads(args.cases.read_text())
    if args.only_case:
        cases = [c for c in cases if c['case_id'] == args.only_case]
        assert len(cases) == 1
    assert not args.short or args.only_case, 'Short protocol restricted to explicit isolated sanity case'
    assert cases and len({c['app'] for c in cases}) == len(cases)
    assert len({c['case_id'] for c in cases}) == len(cases)
    for case in cases:
        assert case['app'].replace('_', '').isalnum()
        assert type(case['operations']) is int and case['operations'] > 0
        if case.get('adapter_module'):
            adapter = ROOT / 'jaseci_external_tools' / (case['adapter_module'].replace('.', '/') + '.py')
            assert adapter.is_file(), adapter
            files.add(adapter)
    resources = None
    if args.native_ready:
        from remote_owned import ssh
        local = shutil.disk_usage(ROOT).free
        available = next(int(x.split()[1])*1024 for x in Path('/proc/meminfo').read_text().splitlines() if x.startswith('MemAvailable:'))
        assert local > 3*1024**3, '2GiB local free floor plus 1GiB rolling public capture/cache allowance'
        assert available > 6*1024**3
        probe = subprocess.run(ssh()+['python3 -'], input="import shutil,json;print(json.dumps({'free_bytes':shutil.disk_usage('/home/baichuan').free}))", text=True, capture_output=True, timeout=30)
        assert probe.returncode == 0, probe.stderr
        remote = json.loads(probe.stdout)
        # New single-app Atlas scope: 1GiB PG plus 256MiB archive caps.
        # Old full-study 14GiB admission check remains unchanged.
        assert remote['free_bytes'] > 10*1024**3 + 1280*1024**2, '10GiB floor +1GiB new Atlas PG +256MiB archives'
        resources = dict(local_free=local, local_floor=2*1024**3,
            rolling_raw_cell_cap=512*1024**2, local_archive_cap=128*1024**2,
            cache_proof_misc_allowance=384*1024**2, remote_free=remote['free_bytes'],
            remote_free_floor=10*1024**3, remote_PG_allowance=1024**3,
            remote_archive_cap=256*1024**2, host_available=available,
            host_available_floor=2*1024**3)
    out.mkdir(parents=True)
    # Persist mutable outer-harness/app bytes, not just their hashes. Runtime
    # bytes already have independently frozen snapshot counterparts.
    immutable = {}
    for row in freeze['files']:
        for key in ('live', 'snapshot'):
            immutable[row[key]['path']] = row['snapshot']
    copies = out / 'source-copies'; copies.mkdir()
    copy_map = []
    new_files = set()
    for path in sorted(files):
        original = ref(path)
        preserved = immutable.get(original['path'])
        if preserved is None:
            target = copies / (original['sha256'] + path.suffix)
            if not target.exists():
                target.write_bytes(path.read_bytes())
            preserved = ref(target)
            assert preserved['sha256'] == original['sha256']
            new_files.add(target)
        copy_map.append(dict(original=original, preserved=preserved))
    copy_receipt = out / 'source-copy-map.json'
    copy_receipt.write_text(json.dumps(copy_map, indent=2)+'\n')
    files.update(new_files); files.add(copy_receipt)
    source = out / 'source-manifest.json'
    source.write_text(json.dumps(dict(files=[ref(p) for p in sorted(files)],
                                     source_start_passed=True), indent=2) + '\n')
    plan = dict(study=STUDY, created=datetime.datetime.now(datetime.timezone.utc).isoformat(),
                cases=cases, case_registry=ref(args.cases), arms=ARMS,
                main=phase(cases, 3, 1, 2, 3 if args.short else 8), pilot=phase(cases, 1, 1, 1, 2),
                stage_scope='isolated-new-app-short' if args.short else 'full-four-figure-E2E',
                fixture_seed=42, runtime_plan=ref(runtime_path), source_manifest=ref(source),
                database_endpoint=dict(hostname='clarity1.eecs.umich.edu', pinned_ipv4='141.212.48.139',
                    strict_host_key_alias='clarity1.eecs.umich.edu', reason='Avoid DNS failure before remote control command; same verified server'),
                application_baseline=dict(jdrive='Current committed single-query children alias app; historical setup/fixture/oracle retained',
                    runtime='Caller-bound current freeze including alias fix and two-validator cycle repair',
                    evidence=[ref(p) for p in args.evidence]),
                resources=resources, capacity_status='fresh_capacity_passed' if resources else 'pending',
                output=str(out / 'native'), native_ready=bool(resources), apps_launched=False)
    (out / 'plan.json').write_text(json.dumps(plan, indent=2) + '\n')
    print(json.dumps(dict(source_bound=True, native_ready=bool(resources), plan=ref(out / 'plan.json'),
                          source_files=len(files), pilot=plan['pilot'], main=plan['main'])))


if __name__ == '__main__':
    main()
