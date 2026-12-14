"""Read saved, completed Atlas evidence only; no runtime/DB imports or mutation."""
import argparse
import csv
import gzip
import hashlib
import json
from collections import defaultdict
from pathlib import Path
from statistics import mean

ROOT = Path(__file__).resolve().parents[2]
STUDY = ROOT / 'project-notes/measurements/visitweave-cyclic-full-20261213'


def ref(p):
    return {'path': str(p), 'sha256': hashlib.sha256(p.read_bytes()).hexdigest()}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    analysis = STUDY / 'full-results-v1/analysis'
    manifest = json.loads((analysis / 'manifest.json').read_text())
    checked = []
    for name in ('requests.csv', 'mechanism-scope-rows.csv'):
        p = analysis / name
        expected = next(x for x in manifest['files'] if x['path'] == str(p))
        assert ref(p)['sha256'] == expected['sha256']
        checked.append(ref(p))
    with (analysis / 'requests.csv').open() as f:
        requests = [x for x in csv.DictReader(f) if x['app'] == 'atlas_lineage'
                    and x['stage'] == 'main' and x['phase'] == 'evaluation']
    assert len(requests) == 3 * 3 * 8 * 3
    keys = {(r['arm'], r['repeat'], r['request_id']) for r in requests}
    assert len(keys) == len(requests)
    counts = defaultdict(lambda: defaultdict(int))
    with (analysis / 'mechanism-scope-rows.csv').open() as f:
        for x in csv.DictReader(f):
            key = (x['arm'], x['repeat'], x['request_id'])
            if x['app'] == 'atlas_lineage' and x['stage'] == 'main' and key in keys:
                for k, v in json.loads(x['counts']).items():
                    if type(v) is int:
                        counts[key][k] += v
    processes, operations = [], []
    for mode in ('off', 'base', 'adaptive'):
        for repeat in ('0', '1', '2'):
            rows = [r for r in requests if r['mode'] == mode and r['repeat'] == repeat]
            assert len(rows) == 24
            workflows = {x['workflow'] for x in rows}
            assert len(workflows) == 8
            for w in workflows:
                assert {r['operation_id'] for r in rows if r['workflow'] == w} == {'cyclic_root', 'alternate_scc', 'isolated'}
            http = sum(float(r['http_ms']) for r in rows) / 8
            api = sum(float(r['single_api_wall_ns']) for r in rows) / 8e6
            item = dict(mode=mode, repeat=int(repeat), evaluation_workflows=8,
                        http_ms=http, single_api_wall_ms=api,
                        outside_api_residual_ms=http-api,
                        post_response_drain_control_ms=sum(float(r['drain_control_ms']) for r in rows)/8,
                        sql_sent=sum(int(r['sql_sent']) for r in rows)/8,
                        ready_cycles=sum(int(r['ready_cycles']) for r in rows)/8)
            for name in ('native_declines', 'enqueued', 'snapshot_exports', 'published_paths',
                         'block_wait_count', 'worker_errors'):
                item[name] = sum(counts[(r['arm'], repeat, r['request_id'])][name] for r in rows)/8
            assert item['sql_sent'] == item['ready_cycles'] == 611
            assert all(item[k] == 0 for k in ('enqueued','snapshot_exports','published_paths','block_wait_count','worker_errors'))
            if mode != 'off': assert item['native_declines'] == 426
            processes.append(item)
            for op in ('cyclic_root', 'alternate_scc', 'isolated'):
                z = [r for r in rows if r['operation_id'] == op]
                operations.append(dict(mode=mode, repeat=int(repeat), operation=op,
                    http_ms=mean(float(r['http_ms']) for r in z),
                    single_api_wall_ms=mean(float(r['single_api_wall_ns'])/1e6 for r in z),
                    sql_sent=mean(int(r['sql_sent']) for r in z),
                    purpose_counts=json.loads(z[0]['sql_purpose'])))
    modes = []
    for mode in ('off', 'base', 'adaptive'):
        ps = [p for p in processes if p['mode'] == mode]
        m = {'mode':mode, 'n_processes':3, 'http_process_means_ms':[x['http_ms'] for x in ps]}
        for k in ps[0]:
            if k not in ('mode', 'repeat', 'evaluation_workflows'):
                m[k] = mean(x[k] for x in ps)
        m['percent_vs_off'] = (m['http_ms']/processes[0]['http_ms']-1)*100 if mode == 'off' else None
        modes.append(m)
    for m in modes:
        m['percent_vs_off'] = (m['http_ms']/modes[0]['http_ms']-1)*100
    wire = STUDY / 'delivery-v1/evidence/current-database-exchanges.jsonl.gz'
    # Only retain Atlas shape/count evidence, never other apps' raw records.
    shape_rows = []
    with gzip.open(wire, 'rt') as f:
        for line in f:
            d = json.loads(line)
            if d['app'] != 'atlas_lineage' or not d['cell']['arm'].startswith('jac-'): continue
            assert len(d['requests']) == 24
            sums = defaultdict(int)
            for row in d['counts']:
                assert row['role'] == 'foreground'
                sums[row['shape']] += row['exchanges']
            shape_rows.append({'cell':d['cell'], 'shapes':d['shapes'],
                               'exchanges_per_workflow':{k:v/8 for k,v in sums.items()},
                               'examples':d['examples'], 'archive':d['archive']})
    assert len(shape_rows) == 9
    checked.append(ref(wire))
    args.output.mkdir(parents=True, exist_ok=False)
    out = dict(scope='Saved main evaluation only; 9 independent processes, 72 workflows, 216 HTTP',
        modes=modes, processes=processes, operations=operations,
        timing_limit='API wall time includes DB/network/driver work, not server-only SQL time; residual is not isolated model CPU time',
        scope_limit='No new experiment, algorithm change, or causal overhead ablation',
        input_refs=checked)
    (args.output/'summary.json').write_text(json.dumps(out, indent=2)+'\n')
    (args.output/'sql-shapes.json').write_text(json.dumps(shape_rows, indent=2)+'\n')
    with (args.output/'processes.csv').open('w') as f:
        w = csv.DictWriter(f, fieldnames=list(processes[0])); w.writeheader();w.writerows(processes)
    files = [ref(p) for p in sorted(args.output.iterdir())]
    (args.output/'manifest.json').write_text(json.dumps(dict(passed=True,source=ref(Path(__file__)), files=files),indent=2)+'\n')
    print(json.dumps(modes,indent=2))


if __name__ == '__main__':
    main()
