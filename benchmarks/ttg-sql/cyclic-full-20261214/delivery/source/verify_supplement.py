"""Stopped-only local audit of supplemental receipts, sources and identities.

No runtime imports, SSH, DB, raw archive reads, or native execution. This audits
the saved cleanup receipts; it does not claim a new remote status observation.
"""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import time

STUDY = 'visitweave-cyclic-full-20261213'
FIGURES = 'visitweave-cyclic-figures-20261213'


def ref(path):
    path = Path(path).resolve()
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024**2), b''):
            h.update(block)
    return dict(path=str(path), sha256=h.hexdigest())


def check_ref(row):
    actual = ref(row['path'])
    assert actual['sha256'] == row['sha256'], row['path']
    if 'bytes' in row:
        assert Path(row['path']).stat().st_size == row['bytes']
    return actual


def checked(row):
    check_ref(row)
    return json.loads(Path(row['path']).read_text())


def stopped(state):
    assert state.get('passed', True)
    state = state.get('after', state)
    assert state['pg_status'] == 3 and not state['pidfile_exists']


def successful(index):
    assert index['passed'] and index['source_after_passed'] and index['finished']
    assert not any(index.get(k) for k in ('failure', 'cleanup_error', 'source_error'))


def archive_check(receipt, cell, owner):
    assert receipt['passed'] and receipt['study'] == STUDY and receipt['owner'] == owner['owner']
    archive = receipt['archive']
    assert archive['owner'] == owner['owner']
    assert Path(archive['remote_path']).parent == Path(owner['remote_root']) / 'archives'
    mapping = checked(receipt['member_map'])
    status = checked(receipt['status'])
    journal = checked(receipt['journal'])
    assert mapping['study'] == STUDY and mapping['owner'] == owner['owner']
    members = {row['member']: row for row in mapping['members']}
    assert len(members) == len(mapping['members']) and 'summary.json' in members
    for name, member in members.items():
        assert not Path(name).is_absolute() and '..' not in Path(name).parts
        assert Path(member['original_path']).resolve() == (Path(receipt['sample']) / name).resolve()
    assert journal['passed']
    for key in ('archive', 'summary_archive', 'status', 'member_map', 'remote_full_readback', 'independent_download'):
        assert journal[key] == receipt[key]
    summary = receipt['summary_archive']
    assert summary['archive'] == archive
    assert all(summary[key] == members['summary.json'][key] for key in ('member', 'bytes', 'sha256'))
    readback = receipt['remote_full_readback']
    assert readback['passed'] and readback['full_member_readback']
    assert readback['member_count'] == len(members)
    total = sum(m['bytes'] for m in members.values())
    assert readback['uncompressed_bytes'] == receipt['public_bytes'] == total
    for observed in (receipt['remote_upload'], readback):
        assert observed['passed']
        assert (observed['owner'], observed['path'], observed['sha256'], observed['bytes']) == (
            archive['owner'], archive['remote_path'], archive['sha256'], archive['bytes'])
    download = receipt['independent_download']
    assert download['passed'] and download['independent_ssh_readback']
    assert (download['sha256'], download['bytes']) == (archive['sha256'], archive['bytes'])
    assert receipt['released_bytes'] == total + archive['bytes']
    assert status['passed'] and status['cell'] == cell and status['cleanup_errors'] == []
    assert status['summary_archive'] == summary and status['member_map'] == receipt['member_map']
    stopped(status['stopped'])
    for source in receipt['source'].values(): check_ref(source)
    return status, members


def source_check(plan):
    original = checked(plan['original_sources'])['files']
    for source in original + plan['new_sources']: check_ref(source)
    copy_map = checked(plan['source_copies'])
    assert copy_map['passed']
    declared = {r['path']: r for r in plan['new_sources']}
    assert len(declared) == len(plan['new_sources'])
    assert declared[plan['source_copies']['path']] == plan['source_copies']
    originals, preserved = {}, {}
    for row in copy_map['files']:
        live, copy = row['original'], row['preserved']
        assert declared[live['path']] == live and declared[copy['path']] == copy
        assert live['sha256'] == copy['sha256'] == Path(copy['path']).name
        assert Path(copy['path']).parent == Path(plan['source_copies']['path']).parent / 'source-copies'
        assert Path(live['path']).stat().st_size == Path(copy['path']).stat().st_size == row['bytes']
        originals[live['path']] = live; preserved[copy['path']] = copy
    assert len(originals) == copy_map['original_files'] and len(preserved) == copy_map['preserved_files']
    assert set(declared) == set(originals) | set(preserved) | {plan['source_copies']['path']}
    return dict(original_full_refs=len(original), supplementary_refs=len(declared),
                preserved_originals=len(originals), preserved_copies=len(preserved), map=plan['source_copies'])


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--plan', type=Path, required=True)
    p.add_argument('--full-verification', type=Path, required=True)
    p.add_argument('--output', type=Path, required=True)
    a = p.parse_args()
    plan_ref = ref(a.plan); plan = checked(plan_ref)
    assert plan['study'] == FIGURES and plan['native_ready'] and plan['tasks_bound'] and plan['capacity']
    full = checked(plan['original_plan'])
    runtime = checked(full['runtime_plan'])
    fv_ref = ref(a.full_verification); fv = checked(fv_ref)
    assert fv['passed'] and fv['plan'] == plan['original_plan'] and fv['all_sources_unchanged'] and fv['all_owned_children_exit0']
    assert plan['original_sources'] == full['source_manifest']
    assert full['study'] == STUDY and full['stage_scope'] == 'full-four-figure-E2E'
    native = Path(plan['output']); top_ref = ref(native / 'index.json'); top = checked(top_ref)
    successful(top); assert top['plan'] == plan_ref
    cases = {c['app']: c for c in plan['cases']}
    assert len(cases) == 17 and {(c['app'], c['case_id'], c['operations']) for c in plan['cases']} == {(c['app'], c['case_id'], c['operations']) for c in full['cases']}
    assert plan['counts']['cells'] == 34 and plan['prediction']['cells'] == 9
    prediction = plan['prediction']
    assert prediction['apps'] == ['openmrs_concept_set', 'keycloak_attribute_inheritance', 'openfga_check'] and prediction['repeats'] == 3
    assert {k: prediction[k] for k in ('cold', 'warmup', 'evaluation')} == dict(cold=1, warmup=16, evaluation=8)
    expected_stages = {('counts', app) for app in cases} | {('prediction', app) for app in prediction['apps']}
    assert len(top['rows']) == len(expected_stages) and {(r['kind'], r['app']) for r in top['rows']} == expected_stages
    counts = Counter(); phase_counts = {}; cells = []; stages = []; lifecycles = []; archive_paths = set(); child_count = 0
    for row in top['rows']:
        assert row['status'] == 'passed' and row['exit_code'] == 0 and row['finished'] <= top['finished']
        kind, app = row['kind'], row['app']; case = cases[app]; task = native / kind / app
        assert Path(case['task']).resolve() == (Path(full['output']) / app).resolve()
        assert Path(case['prepared']['path']).resolve() == Path(case['task']).resolve() / 'prepared.json'
        config = checked(case['prepared']); version = checked(case['version']); checked(case['catalog'])
        assert case['version'] == config['version'] and case['catalog'] == config['catalog']
        assert version['environment']['TTG_RUNTIME_SOURCE'] == runtime['environment']['TTG_RUNTIME_SOURCE']
        assert config['case_id'] == case['case_id'] and len(config['prepared']['operations']) == case['operations']
        owner = json.loads((task / 'remote/reservation.json').read_text())
        assert owner['study'] == STUDY
        assert owner == json.loads((Path(case['task']) / 'remote/reservation.json').read_text())
        part_ref = ref(task / 'index.json'); part = checked(part_ref); successful(part)
        assert (part['kind'], part['app'], part['reused_owner']) == (kind, app, owner['owner'])
        assert part['reused_fixture'] == case['prepared']
        expected = {(0, 'jac-off'), (0, 'jac-base-wait')} if kind == 'counts' else {(r, 'jac-adaptive-wait') for r in range(3)}
        assert len(part['rows']) == len(expected) and {(r['cell']['repeat'], r['cell']['arm']) for r in part['rows']} == expected
        outputs = {}
        for entry in part['rows']:
            cell = entry['cell']; assert entry['passed'] and cell['case_id'] == case['case_id']
            status, members = archive_check(entry['archive_receipt'], cell, owner)
            archive = entry['archive_receipt']['archive']; assert archive['remote_path'] not in archive_paths; archive_paths.add(archive['remote_path'])
            declared = {'count': 1} if kind == 'counts' else {k: prediction[k] for k in ('cold', 'warmup', 'evaluation')}
            assert set(status['phases']) == set(declared) and status['workflow_count'] == sum(declared.values())
            for phase, n in declared.items():
                assert status['phases'][phase] == dict(workflows=n, business_requests=n*case['operations'])
                counts[kind+'_workflows'] += n; counts[kind+'_http'] += n*case['operations']
                phase_counts.setdefault(kind+'/'+phase, Counter()).update(status['phases'][phase])
            counts[kind+'_cells'] += 1
            result = checked(entry['output']); assert result['passed']
            outputs[cell['arm']] = result
            if kind == 'counts':
                assert result['native_and_physical_oracles_passed'] and result['cleanup_errors'] == []
                assert result['case_id'] == case['case_id'] and result['business_pid'] == status['business_pid']
                assert result['wait_enabled'] is (cell['arm'] == 'jac-base-wait')
                stopped(result['stopped'])
                catalog = result['refs']['catalog']; checked(catalog)
            else:
                assert result['cell'] == cell and result['business_pid'] == status['business_pid']
                normalized = result['normalized_archive']; member = members['prediction-normalized.json']
                assert all(normalized[k] == member[k] for k in ('member', 'sha256', 'bytes'))
                assert normalized['archive'] == archive
                for key in ('member_map', 'journal'): assert normalized[key] == entry['archive_receipt'][key]
                assert result['normalized_source']['sha256'] == member['sha256']
                assert result['coverage']['requests'] == sum(declared.values())*case['operations']
                assert result['coverage']['valid_evaluation_rows'] + result['coverage']['unknown_evaluation_rows'] == result['coverage']['evaluation_rows']
                assert result['process']['scored'] == result['coverage']['valid_evaluation_rows'] > 0
                assert result['process']['unknown'] == result['coverage']['unknown_evaluation_rows']
                assert (result['process']['app'], result['process']['repeat'], result['process']['pid']) == (app, cell['repeat'], result['business_pid'])
            cells.append(dict(app=app, stage=kind, cell=cell, output=entry['output'],
                **{k: entry['archive_receipt'][k] for k in ('summary_archive', 'status', 'member_map', 'journal')}))
        if kind == 'counts':
            assert part['matched_native_sequence_passed']
            off, base = outputs['jac-off'], outputs['jac-base-wait']
            for key in ('native_accesses', 'native_access_vector_sha256'): assert off[key] == base[key]
            assert off['native_access_vector_sha256']
            for key in ('fixture_sha256', 'input_fingerprint', 'expected_operation_ids'): assert off['workflow'][key] == base['workflow'][key]
        logs = list(task.glob('lifecycle-*.json')); assert len(logs) == 1
        lifecycle = json.loads(logs[0].read_text()); stopped(lifecycle['stopped'])
        assert lifecycle['guard_error'] is None and lifecycle['tunnel_exit'] in (0, -15)
        assert lifecycle['children'] and all(c['exit_code'] == 0 for c in lifecycle['children'])
        child_count += len(lifecycle['children']); lifecycles.append(ref(logs[0])); stages.append(part_ref)
    expected_counts = {kind+'_'+key: plan[kind][key] for kind in ('counts', 'prediction') for key in ('cells', 'workflows', 'http')}
    assert dict(counts) == expected_counts
    source_counts = source_check(plan)
    output = a.output.resolve()
    assert not output.exists() and not output.is_relative_to(native.resolve())
    output.mkdir(parents=True)
    index_path = output / 'completed-cell-index.json'
    index_path.write_text(json.dumps(dict(passed=True, cells=cells), indent=2) + '\n')
    total = {key: sum(plan[kind][key] for kind in ('counts', 'prediction')) for key in ('cells', 'workflows', 'http')}
    combined = {key: fv['total'][key]+total[key] for key in total}
    assert combined == dict(cells=247, workflows=2146, http=6550)
    verification = dict(passed=True, utc=time.time(), plan=plan_ref, full_verification=fv_ref,
        top_index=top_ref, stage_indexes=stages, counts=counts, total=total,
        combined_jac=combined, phase_counts=phase_counts, all_sources_unchanged=True,
        source_closure=source_counts, source_copy_map=plan['source_copies'],
        all_owned_children_exit0=True, owned_children=child_count, lifecycle_refs=lifecycles,
        saved_owned_PG_stopped=True, all_count_vectors_match=True, cell_index=ref(index_path),
        source=ref(__file__), scope='Local saved receipt/source audit after stop; no new remote probe or raw archive read; count grouping and prediction arithmetic reviewed separately')
    (output / 'verification.json').write_text(json.dumps(verification, indent=2) + '\n')
    print(json.dumps(dict(passed=True, total=total, combined_jac=combined, verification=ref(output/'verification.json'))))


if __name__ == '__main__':
    main()
