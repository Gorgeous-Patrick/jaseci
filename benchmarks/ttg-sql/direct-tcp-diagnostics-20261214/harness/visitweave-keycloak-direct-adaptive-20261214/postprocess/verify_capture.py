"""Post-stop local receipt audit. Root supplies fresh read-only remote status."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import time

STUDY = 'visitweave-keycloak-direct-adaptive-20261214'


def ref(path):
    path = Path(path).resolve()
    return dict(path=str(path), sha256=hashlib.sha256(path.read_bytes()).hexdigest())


def checked(reference):
    path = Path(reference['path'])
    raw = path.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == reference['sha256'], str(path)
    if 'bytes' in reference:
        assert len(raw) == reference['bytes']
    return json.loads(raw)


def stopped(state):
    assert state.get('passed', True)
    state = state.get('after', state)
    assert state['pg_status'] == 3 and not state['pidfile_exists']


def write(path, value):
    with path.open('x') as stream:
        stream.write(json.dumps(value, indent=2) + '\n')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--owner-status', type=Path, required=True)
    parser.add_argument('--index-output', type=Path, required=True)
    parser.add_argument('--verification-output', type=Path, required=True)
    args = parser.parse_args()
    assert not args.index_output.exists() and not args.verification_output.exists()
    plan = json.loads(args.plan.read_text())
    assert plan['study'] == STUDY
    native = Path(plan['output'])
    suite_path = native / 'suite-index.json'
    suite = json.loads(suite_path.read_text())
    assert suite['passed'] and suite['source_after_passed'] and not suite.get('error')
    assert Path(suite['plan']).resolve() == args.plan.resolve()
    cases = {c['app']: c for c in plan['cases']}
    assert len(cases) == len(plan['cases']) and suite['planned_cases'] == plan['cases']
    assert suite['planned_cells'] == {stage: plan[stage]['cells'] for stage in ('pilot', 'main')}
    assert set(plan['arms']) == {'jac-off', 'jac-base-wait', 'jac-adaptive-wait'}
    stage_rows = {(r['app'], r['stage']): r for r in suite['rows']}
    assert len(stage_rows) == len(suite['rows']) == 3*len(cases)
    assert set(stage_rows) == {(app, stage) for app in cases for stage in ('prepare', 'pilot', 'main')}
    assert all(r['exit_code'] == 0 and r['status'] == 'passed' for r in suite['rows'])
    owner_document = json.loads(args.owner_status.read_text())
    assert owner_document['passed'] and owner_document['captured'] >= suite['finished']
    assert owner_document['plan'] == ref(args.plan)
    owner_rows = {r['app']: r for r in owner_document['owners']}
    assert len(owner_rows) == len(owner_document['owners']) == len(cases) and set(owner_rows) == set(cases)
    counts, phases = Counter(), {}
    cells, owners, lifecycles = [], [], []
    archive_bytes = 0
    child_count = 0
    archive_names = set()
    for app, case in cases.items():
        task = native / app
        config = json.loads((task / 'prepared.json').read_text())
        assert config['case_id'] == case['case_id'] and config['arms'] == plan['arms']
        reservation_ref = ref(task / 'remote/reservation.json')
        reservation = checked(reservation_ref)
        owner = owner_rows[app]
        assert owner['reservation'] == reservation_ref
        assert reservation['study'] == STUDY
        stopped(owner['state'])
        if 'owner' in owner['state']:
            assert owner['state']['owner'] == reservation['owner']
        owners.append(owner)
        for stage in ('pilot', 'main'):
            repeats = plan[stage]['repeats']
            accepted_ref = stage_rows[(app, stage)]['accepted_index']
            assert Path(accepted_ref['path']).resolve() == (task / stage / 'index.json').resolve()
            index = checked(accepted_ref)
            assert index['passed'] and index['source_after_passed'] and not index.get('failure')
            for source in checked(index['sources']):
                assert ref(source['path'])['sha256'] == source['sha256']
            expected = {(rep, arm) for rep in range(repeats) for arm in plan['arms']}
            assert {(r['cell']['repeat'], r['cell']['arm']) for r in index['rows']} == expected
            assert len(index['rows']) == len(expected)
            for row in index['rows']:
                assert row['passed'] and row['cell']['case_id'] == case['case_id']
                receipt = row['archive_receipt']
                assert receipt['passed'] and receipt['study'] == STUDY
                assert receipt['owner'] == reservation['owner']
                archive = receipt['archive']
                assert archive['owner'] == reservation['owner']
                assert Path(archive['remote_path']).parent == Path(reservation['remote_root']) / 'archives'
                assert archive['remote_path'] not in archive_names
                archive_names.add(archive['remote_path'])
                mapping = checked(receipt['member_map'])
                status = checked(receipt['status'])
                journal = checked(receipt['journal'])
                assert mapping['study'] == STUDY and mapping['owner'] == reservation['owner']
                members = {r['member']: r for r in mapping['members']}
                assert len(members) == len(mapping['members'])
                for name in members:
                    assert not Path(name).is_absolute() and '..' not in Path(name).parts
                for key in ('archive', 'summary_archive', 'status', 'member_map', 'remote_full_readback', 'independent_download'):
                    assert journal[key] == receipt[key]
                assert journal['passed']
                summary = receipt['summary_archive']
                assert summary['archive'] == archive
                assert row['summary']['sha256'] == summary['sha256']
                assert all(summary[key] == members['summary.json'][key] for key in ('member', 'bytes', 'sha256'))
                readback = receipt['remote_full_readback']
                assert readback['passed'] and readback['full_member_readback']
                assert readback['member_count'] == len(members)
                assert readback['uncompressed_bytes'] == sum(m['bytes'] for m in members.values())
                for record in (receipt['remote_upload'], readback):
                    assert record['passed']
                    assert (record['owner'], record['path'], record['sha256'], record['bytes']) == (
                        archive['owner'], archive['remote_path'], archive['sha256'], archive['bytes'])
                download = receipt['independent_download']
                assert download['passed'] and download['sha256'] == archive['sha256'] and download['bytes'] == archive['bytes']
                assert status['passed'] and status['cell'] == row['cell'] and status['cleanup_errors'] == []
                assert status['summary_archive'] == summary and status['member_map'] == receipt['member_map']
                stopped(status['stopped'])
                assert set(status['phases']) == {'cold', 'warmup', 'evaluation'}
                assert status['workflow_count'] == sum(plan[stage][p] for p in status['phases'])
                for phase, value in status['phases'].items():
                    assert value == dict(workflows=plan[stage][phase], business_requests=plan[stage][phase] * case['operations'])
                    counts[stage + '_workflows'] += value['workflows']
                    counts[stage + '_http'] += value['business_requests']
                    phases.setdefault(stage + '/' + phase, Counter()).update(value)
                counts[stage + '_cells'] += 1
                archive_bytes += archive['bytes']
                cells.append(dict(app=app, stage=stage, cell=row['cell'], summary_archive=summary,
                    status=receipt['status'], member_map=receipt['member_map'], journal=receipt['journal']))
        logs = list(task.glob('lifecycle-*.json'))
        assert len(logs) == 3
        for path in logs:
            value = json.loads(path.read_text())
            assert value['guard_error'] is None
            stopped(value['stopped'])
            assert all(c['exit_code'] == 0 for c in value['children'])
            assert value['tunnel_exit'] in (0, -15)
            child_count += len(value['children'])
            lifecycles.append(ref(path))
    expected_counts = {stage+'_'+field: plan[stage][field] for stage in ('pilot', 'main')
                       for field in ('cells', 'workflows', 'http')}
    assert dict(counts) == expected_counts
    sources = checked(plan['source_manifest'])['files']
    for source in sources:
        assert ref(source['path'])['sha256'] == source['sha256']
    write(args.index_output, dict(passed=True, cells=cells))
    write(args.verification_output, dict(passed=True, utc=time.time(), counts=counts,
        total={field:sum(plan[stage][field] for stage in ('pilot','main')) for field in ('cells','workflows','http')}, phase_counts=phases,
        source_files=len(sources), all_sources_unchanged=True, owned_children=child_count,
        all_owned_children_exit0=True, owners=owners, owner_status=ref(args.owner_status),
        lifecycle_refs=lifecycles, archives=len(cells), archive_bytes=archive_bytes,
        cell_index=ref(args.index_output), suite=ref(suite_path), plan=ref(args.plan),
        verifier=ref(__file__), performance_analysis_deferred=True))


if __name__ == '__main__':
    main()
