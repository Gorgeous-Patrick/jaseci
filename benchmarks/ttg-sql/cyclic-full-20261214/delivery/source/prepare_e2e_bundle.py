"""Package completed compact E2E results for the unchanged four-figure reader.

No runtime, plotting, DB, raw archive, or remote imports. This helper lives
outside the capture/supplement source closures and never edits either result.
"""
import argparse
import ast
import csv
import hashlib
import json
import math
from pathlib import Path
import shutil
import statistics

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_STYLE = ROOT / 'reproduction/visitweave-cyclic-figures-20261213/delivery/style-v1/plot_e2e.py'


def ref(path):
    path = Path(path).resolve()
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024**2), b''):
            h.update(block)
    return dict(path=str(path), sha256=h.hexdigest())


def checked(row):
    assert ref(row['path'])['sha256'] == row['sha256'], row['path']
    return json.loads(Path(row['path']).read_text())


def close(actual, expected):
    assert math.isfinite(actual) and math.isclose(actual, expected, rel_tol=1e-12, abs_tol=1e-9), (actual, expected)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--results', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--style-reader', type=Path, default=DEFAULT_STYLE)
    parser.add_argument('--include-detail-csv', action='store_true')
    args = parser.parse_args()
    results = args.results.resolve()
    verification_ref = ref(results / 'verification.json')
    verification = checked(verification_ref)
    assert verification['passed'] and verification['all_sources_unchanged'] and verification['all_owned_children_exit0']
    for owner in verification['owners']:
        assert owner['state']['pg_status'] == 3 and not owner['state']['pidfile_exists']
    full_ref = verification['plan']
    full = checked(full_ref)
    assert full['study'] == 'visitweave-cyclic-full-20261213'
    assert full['stage_scope'] == 'full-four-figure-E2E' and full['main']['evaluation'] == 8
    assert full['main']['repeats'] == 3 and len(full['cases']) == 17
    expected = {stage+'_'+key: full[stage][key] for stage in ('pilot', 'main') for key in ('cells', 'workflows', 'http')}
    assert verification['counts'] == expected
    manifest_ref = ref(results / 'analysis/manifest.json')
    manifest = checked(manifest_ref)
    assert manifest['passed']
    extraction = checked(manifest['extraction'])
    assert extraction['passed'] and extraction['plan'] == full_ref and extraction['verification'] == verification_ref
    sources = {Path(r['path']).name: r for r in manifest['files']}
    performance = checked(sources['performance.json'])
    modes = ('off', 'base', 'adaptive')
    rows = {(r['case_id'], r['mode']): r for r in performance}
    assert len(rows) == len(performance) == 3*len(full['cases'])
    assert set(rows) == {(c['case_id'], mode) for c in full['cases'] for mode in modes}
    # Read literal data labels only. Do not import matplotlib or alter plot code.
    tree = ast.parse(args.style_reader.read_text())
    assignments = {n.targets[0].id: n.value for n in tree.body if isinstance(n, ast.Assign)
                   and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name)}
    style_modes = {key: name for key, name, color in ast.literal_eval(assignments['MODES'])}
    assert set(style_modes) == set(modes)
    table = []
    for case in full['cases']:
        off = rows[(case['case_id'], 'off')]['mean_ms']
        for mode in modes:
            row = rows[(case['case_id'], mode)]
            assert row['stage'] == 'main' and row['phase'] == 'evaluation'
            assert row['n_processes'] == 3
            vectors = row['workflow_vectors_ms']
            points = json.loads(row['process_means_ms'])
            assert len(points) == len(vectors) == 3 and all(len(v) == 8 for v in vectors)
            for vector, point in zip(vectors, points):
                assert all(math.isfinite(value) and value > 0 for value in vector)
                close(point, statistics.mean(vector))
            close(row['mean_ms'], statistics.mean(points))
            close(row['min_process_ms'], min(points)); close(row['max_process_ms'], max(points))
            close(row['ratio_to_off'], row['mean_ms']/off)
            close(row['change_vs_off_pct'], 100*(row['mean_ms']/off-1))
            table.append(dict(case_id=case['case_id'], application=case.get('label', row['label']),
                mode=style_modes[mode], mean_ms=row['mean_ms'], min_process_mean_ms=row['min_process_ms'],
                max_process_mean_ms=row['max_process_ms']))
    output = args.output.resolve()
    assert not output.exists() and not output.is_relative_to(results)
    assert not output.is_relative_to(Path(full['output']).resolve())
    output.mkdir(parents=True)
    table_path = output / 'e2e-workflows.csv'
    with table_path.open('x', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(table[0])); writer.writeheader(); writer.writerows(table)
    files = {table_path.name: ref(table_path)}
    for name, source in [('current-e2e-performance.json', sources['performance.json']), ('current-e2e-verification.json', verification_ref)]:
        assert ref(source['path']) == source
        shutil.copyfile(source['path'], output / name); files[name] = ref(output / name)
    if args.include_detail_csv:
        for old, new in [('workflows.csv', 'current-process-workflows.csv'), ('process-phases.csv', 'current-process-phases.csv')]:
            source = sources[old]; assert ref(source['path']) == source
            shutil.copyfile(source['path'], output / new); files[new] = ref(output / new)
    bundle = dict(passed=True, full_plan=full_ref, files=files, verification=verification_ref,
        analysis_manifest=manifest_ref, style_reader=ref(args.style_reader), source=ref(__file__),
        points=len(table), method='Mean8 complete workflow HTTP sums per process, then equal mean3 processes; whiskers are min/max process means, no CI',
        style='Unmodified reader data-key labels; presentation geometry/colors unchanged')
    (output / 'e2e-bundle.json').write_text(json.dumps(bundle, indent=2) + '\n')
    print(json.dumps(dict(passed=True, points=len(table), e2e_bundle=ref(output / 'e2e-bundle.json'))))


if __name__ == '__main__':
    main()
