"""Independent arithmetic check of the complete, verified portable observations.

Stopped-only; no runtime, DB, native execution, or changes to scoring cohorts.
"""
import argparse
from collections import defaultdict
import gzip
import hashlib
import json
import math
from pathlib import Path
import resource


def ref(path):
    path = Path(path).resolve()
    return dict(path=str(path), sha256=hashlib.sha256(path.read_bytes()).hexdigest())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--observations', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    a = parser.parse_args()
    resource.setrlimit(resource.RLIMIT_AS, (6 * 1024**3, 6 * 1024**3))
    assert not a.output.exists()
    plan = json.loads(a.plan.read_text())
    native = Path(plan['output'])
    top = json.loads((native / 'index.json').read_text())
    assert top['passed'] and top['source_after_passed'] and top['finished']
    verified = json.loads(a.observations.with_suffix(a.observations.suffix + '.verified.json').read_text())
    assert verified['passed'] and verified['sha256'] == ref(a.observations)['sha256']
    with gzip.open(a.observations, 'rt') as stream:
        data = json.load(stream)
    assert len(data['observations']) == verified['observations']
    assert len(data['coverage']) == verified['cells'] == 9
    groups = defaultdict(lambda: dict(valid=0, unknown=0, error2=0., constant2=0., absolute=0., prediction=0., actual=0.))
    for row in data['observations']:
        assert row['kind'] == 'count' and row['unit'] == 'count_per_native_source_activation'
        if row['phase'] != 'evaluation':
            continue
        group = groups[(row['app'], str(row['process_id']))]
        if row['prediction'] is None or row['actual'] is None:
            group['unknown'] += 1
            continue
        assert row['prediction_time'] < row['native_entry_sequence'] < row['outcome_time']
        assert row['unknown_reason'] is None
        prediction, actual = row['prediction'], row['actual']
        assert math.isfinite(prediction) and math.isfinite(actual)
        group['valid'] += 1
        group['error2'] += (prediction - actual)**2
        group['constant2'] += (1 - actual)**2
        group['absolute'] += abs(prediction - actual)
        group['prediction'] += prediction
        group['actual'] += actual
    results = []
    for app in plan['prediction']['apps']:
        stage = json.loads((native / 'prediction' / app / 'index.json').read_text())
        assert stage['passed'] and len(stage['rows']) == 3
        for cell in stage['rows']:
            assert ref(cell['output']['path']) == cell['output']
            compact = json.loads(Path(cell['output']['path']).read_text())
            process = compact['process']; group = groups.pop((app, str(process['pid'])))
            assert group['valid'] == process['scored'] and group['unknown'] == process['unknown']
            values = {key: group[component] / group['valid'] for key, component in (
                ('count_mse', 'error2'), ('constant1_mse', 'constant2'), ('mae', 'absolute'),
                ('mean_prediction', 'prediction'), ('mean_actual', 'actual'))}
            for key, value in values.items():
                assert math.isclose(value, process[key], rel_tol=1e-10, abs_tol=1e-12), (app, key, value, process[key])
            results.append(dict(app=app, repeat=process['repeat'], process_id=process['pid'],
                valid=group['valid'], unknown=group['unknown'], recomputed=values, compact=cell['output']))
    assert not groups and len(results) == 9
    receipt = dict(passed=True, observation_rows=verified['observations'], processes=results,
        input=ref(a.observations), plan=ref(a.plan), source=ref(__file__),
        scope='Recomputed all valid paired evaluation rows; cold/unknown retained, excluded from scoring; same per-process weighting. No inference for unvisited frontiers.')
    a.output.write_text(json.dumps(receipt, indent=2) + '\n')
    print(json.dumps(dict(passed=True, rows=verified['observations'], processes=9, receipt=ref(a.output))))


if __name__ == '__main__':
    main()
