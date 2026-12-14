"""Summarize the six accepted external main processes, keeping every vector."""
import argparse
import hashlib
import json
from pathlib import Path
import statistics


def ref(path):
    path = Path(path).resolve()
    return dict(path=str(path), sha256=hashlib.sha256(path.read_bytes()).hexdigest())


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--directory', required=True, type=Path)
    p.add_argument('--output', required=True, type=Path)
    a = p.parse_args()
    index_path = a.directory / 'index.json'
    index = json.loads(index_path.read_text())
    assert index['passed'] and index['source_after_passed'] and not a.output.exists()
    groups = {arm: [] for arm in ('sequelize', 'reformulator')}
    for row in index['rows']:
        if row['stage'] != 'main':
            continue
        assert row['passed'] and ref(row['performance']['path']) == row['performance']
        data = json.loads(Path(row['performance']['path']).read_text())
        assert data['cell'] == row['cell']
        values = [w['total_http_ms'] for w in data['workflows'] if w['phase'] == 'evaluation']
        assert len(values) == 8 and all(x > 0 for x in values)
        groups[row['cell']['arm']].append(dict(repeat=row['cell']['repeat'],
            pid=data['business_pid'], workflows_ms=values, mean_ms=statistics.mean(values), source=row['performance']))
    result = {}
    for arm, rows in groups.items():
        assert len(rows) == 3 and {r['repeat'] for r in rows} == {0, 1, 2}
        points = [r['mean_ms'] for r in sorted(rows, key=lambda r: r['repeat'])]
        result[arm] = dict(mean_ms=statistics.mean(points), min_process_ms=min(points),
                          max_process_ms=max(points), process_means_ms=points, processes=rows)
    ratio = result['reformulator']['mean_ms'] / result['sequelize']['mean_ms']
    report = dict(passed=True, rows=result, reformulator_ratio_to_original=ratio,
        change_percent=100*(ratio-1), index=ref(index_path), source=ref(__file__),
        interpretation='Separate external batch; identical generated code has no algorithmic runtime difference. Observed variation is not a demonstrated optimization effect. No cross-language causal attribution.')
    a.output.write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(dict(passed=True, means={k:v['mean_ms'] for k,v in result.items()}, ratio=ratio, output=ref(a.output))))


if __name__ == '__main__':
    main()
