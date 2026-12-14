"""Post-stop descriptive exports; actual recorded costs, no model or CI estimates."""
import argparse
import ast
from collections import defaultdict
import csv
import hashlib
import json
import math
from pathlib import Path
import statistics

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
MODES = {'jac-off': 'off', 'jac-base-wait': 'base', 'jac-adaptive-wait': 'adaptive'}
ADDITIVE = ('http_ms', 'drain_control_ms', 'sql_sent', 'ready_cycles', 'single_api_wall_ns',
            'batch_send_ready_wall_ns', 'wait_evidence_requests', 'any_wait_requests')


def ref(path):
    path = Path(path).resolve()
    return dict(path=str(path), sha256=hashlib.sha256(path.read_bytes()).hexdigest())


def checked(reference):
    raw = Path(reference['path']).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == reference['sha256']
    return json.loads(raw)


def csvfile(path, rows):
    assert rows, path
    fields = list(dict.fromkeys(k for row in rows for k in row))
    with path.open('w', newline='') as stream:
        writer = csv.DictWriter(stream, fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: json.dumps(v, sort_keys=True) if isinstance(v, (dict, list)) else v
                             for k, v in row.items()})


def sums(rows):
    return {key: sum(row[key] for row in rows) for key in ADDITIVE}


def render(rows, cases, output):
    """Reuse the original draw_http function body, changing only its title/labels."""
    source = ROOT / 'reproduction/ttg-complete-report-20261207/render.py'
    tree = ast.parse(source.read_text())
    function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'draw_http')
    old_title = 'Same complete workflow: Off / TTG Base / TTG Adaptive'
    replacements = 0
    for node in ast.walk(function):
        if isinstance(node, ast.Constant) and node.value == old_title:
            node.value = 'Same complete workflow: Off / VisitWeave Base + wait / VisitWeave Adaptive + wait'
            replacements += 1
    assert replacements == 1
    namespace = dict(json=json, MODES=('off', 'base', 'adaptive'),
                     LABELS=('Off', 'VisitWeave Base + wait', 'VisitWeave Adaptive + wait'),
                     COLORS=('#808b96', '#247ba0', '#d17827'))
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(source), 'exec'), namespace)
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    plt.rcParams.update({'font.size': 8, 'pdf.fonttype': 42, 'svg.fonttype': 'none'})
    namespace['draw_http'](rows, cases, output, plt)
    return ref(source)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--extracted', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--render', action='store_true')
    args = parser.parse_args()
    complete = json.loads((args.extracted / 'completed.json').read_text())
    assert complete['passed'] and complete['plan'] == ref(args.plan)
    reduced = Path(complete['reduced']['path'])
    assert reduced.name == 'cells.jsonl', 'Summary analysis requires summary reduction, not SQL-shape records'
    assert ref(reduced) == complete['reduced']
    plan = checked(complete['plan'])
    total_cells = sum(plan[stage]['cells'] for stage in ('pilot', 'main'))
    assert complete['cells'] == total_cells
    cases = {c['app']: c for c in plan['cases']}
    requests, workflows, processes, wait_scopes, mechanism_scopes, roles, categories = [], [], [], [], [], [], []
    seen = set()
    with reduced.open() as stream:
        for line in stream:
            cell = json.loads(line)
            app, stage, identity = cell['app'], cell['stage'], cell['cell']
            key = (app, stage, identity['arm'], identity['repeat'])
            assert key not in seen
            seen.add(key)
            base = dict(app=app, case_id=identity['case_id'], stage=stage, arm=identity['arm'],
                        mode=MODES[identity['arm']], repeat=identity['repeat'],
                        summary_sha256=cell['summary_archive']['sha256'])
            metrics = {m['request']: m for m in cell['business_request_metrics']}
            assert len(metrics) == len(cell['business_request_metrics'])
            wait = defaultdict(list)
            for ordinal, scope in enumerate(cell['block_wait_evidence']):
                assert scope['request_id'] in metrics
                assert scope['block_wait_enabled'] is (identity['arm'] != 'jac-off')
                wait[scope['request_id']].append(scope)
                wait_scopes.append(dict(base, scope_row_ordinal=ordinal, **scope))
            for ordinal, scope in enumerate(cell['mechanism']['scopes']):
                assert scope['request_id'] in metrics
                mechanism_scopes.append(dict(base, scope_row_ordinal=ordinal, **scope))
            for role in cell['request_role_counts']:
                assert role['request_id'] in metrics
                roles.append(dict(base, **role))
            own_workflows = []
            own_request_ids = set()
            for workflow in cell['workflows']:
                wr = []
                for q in workflow['business_requests']:
                    rid = q['request_id']
                    assert rid not in own_request_ids
                    own_request_ids.add(rid)
                    metric = metrics[rid]
                    assert math.isfinite(q['http_ms']) and q['http_ms'] > 0
                    assert math.isclose(metric['HTTP_ms'], q['http_ms'], rel_tol=1e-9, abs_tol=1e-9)
                    assert q['post_response_drain']['pending'] == 0
                    scope_rows = wait[rid]
                    row = dict(base, phase=workflow['phase'], workflow=workflow['index'],
                        request_id=rid, operation_id=q['operation_id'], http_ms=q['http_ms'],
                        drain_control_ms=q['post_response_drain_wall_ms'],
                        sql_sent=metric['SQL_observed_sent'], ready_cycles=metric['actual_Ready_cycles'],
                        single_api_wall_ns=metric['single_API_wall_ns'],
                        batch_send_ready_wall_ns=metric['actual_batch_send_Ready_wall_ns'],
                        single_api_calls=metric['single_API_calls'], batch_api_exchanges=metric['actual_batch_API_exchanges'],
                        wait_scope_rows=len(scope_rows), wait_evidence_requests=int(bool(scope_rows)),
                        any_wait_requests=int(any(s['block_wait_count'] > 0 for s in scope_rows)),
                        sql_status=metric['SQL_status'], sql_purpose=metric['purpose'], sql_kind=metric['SQL_kind'],
                        drain=q['post_response_drain'])
                    requests.append(row); wr.append(row)
                    for category, values in [('status', metric['SQL_status']), ('purpose', metric['purpose']), ('kind', metric['SQL_kind'])]:
                        for name, count in values.items():
                            categories.append(dict(base, phase=workflow['phase'], workflow=workflow['index'],
                                request_id=rid, category=category, name=name, statements=count))
                assert len(wr) == cases[app]['operations']
                total = sums(wr)
                assert math.isclose(total['http_ms'], workflow['total_http_ms'], rel_tol=1e-12)
                row = dict(base, phase=workflow['phase'], workflow=workflow['index'], requests=len(wr), **total)
                workflows.append(row); own_workflows.append(row)
            assert own_request_ids == set(metrics)
            for phase in ('cold', 'warmup', 'evaluation'):
                selected = [w for w in own_workflows if w['phase'] == phase]
                assert len(selected) == plan[stage][phase]
                totals = sums(selected)
                processes.append(dict(base, phase=phase, workflows=len(selected),
                    requests=sum(w['requests'] for w in selected),
                    **{key + '_mean_per_workflow': value / len(selected) for key, value in totals.items()},
                    http_vector_ms=[w['http_ms'] for w in selected],
                    drain_vector_ms=[w['drain_control_ms'] for w in selected],
                    sql_sent_vector=[w['sql_sent'] for w in selected], ready_cycles_vector=[w['ready_cycles'] for w in selected],
                    **{key + '_total': value for key, value in totals.items()}))
    expected = {(app, stage, arm, rep) for app in cases for stage in ('pilot', 'main')
                for arm in plan['arms'] for rep in range(plan[stage]['repeats'])}
    assert seen == expected and len(seen) == total_cells
    for stage in ('pilot', 'main'):
        assert sum(r['stage'] == stage for r in requests) == plan[stage]['http']
        assert sum(r['stage'] == stage for r in workflows) == plan[stage]['workflows']
    performance = []
    phase_means = []
    for app, case in cases.items():
        for stage in ('pilot', 'main'):
            for phase in ('cold', 'warmup', 'evaluation'):
                groups = {mode: sorted((p for p in processes if p['app'] == app and p['stage'] == stage
                           and p['phase'] == phase and p['mode'] == mode), key=lambda p: p['repeat'])
                          for mode in MODES.values()}
                off = [p['http_ms_mean_per_workflow'] for p in groups['off']]
                for mode, group in groups.items():
                    means = [p['http_ms_mean_per_workflow'] for p in group]
                    assert len(means) == plan[stage]['repeats']
                    mean = statistics.mean(means)
                    row = dict(app=app, case_id=case['case_id'], label=app.replace('_', ' '), category='measured',
                        stage=stage, phase=phase, mode=mode, mean_ms=mean,
                        min_process_ms=min(means), max_process_ms=max(means), n_processes=len(means),
                        ratio_to_off=mean / statistics.mean(off), change_vs_off_pct=100 * (mean / statistics.mean(off) - 1),
                        process_means_ms=json.dumps(means), paired_ratios_to_off=json.dumps([a / b for a, b in zip(means, off)]),
                        workflow_vectors_ms=[p['http_vector_ms'] for p in group],
                        **{key + '_mean_per_workflow': statistics.mean(p[key + '_mean_per_workflow'] for p in group)
                           for key in ADDITIVE if key != 'http_ms'})
                    phase_means.append(row)
                    if stage == 'main' and phase == 'evaluation':
                        performance.append(row)
    args.output.mkdir(parents=True, exist_ok=False)
    for name, rows in [('requests', requests), ('workflows', workflows), ('process-phases', processes),
                       ('phase-means', phase_means), ('performance', performance), ('request-role-counts', roles),
                       ('request-sql-categories', categories), ('wait-scope-rows', wait_scopes),
                       ('mechanism-scope-rows', mechanism_scopes)]:
        csvfile(args.output / (name + '.csv'), rows)
    (args.output / 'performance.json').write_text(json.dumps(performance, indent=2) + '\n')
    renderer = None
    if args.render:
        renderer = render(performance, [dict(case_id=c['case_id'], label=app.replace('_', ' '), category='measured')
                                      for app, c in cases.items()], args.output)
    outputs = [ref(p) for p in sorted(args.output.iterdir()) if p.is_file()]
    (args.output / 'manifest.json').write_text(json.dumps(dict(passed=True, source=ref(__file__),
        extraction=ref(args.extracted / 'completed.json'), renderer=renderer, files=outputs,
        counts=dict(cells=len(seen), main_cells=plan['main']['cells'], requests=len(requests), workflows=len(workflows)),
        interpretation=f"Scope: {plan.get('stage_scope', 'declared study')}. Main estimate: mean of {plan['main']['evaluation']} evaluation workflow HTTP sums per process, then equal mean of {plan['main']['repeats']} fresh processes. Cold/warmup/pilot separate. Vectors/ranges descriptive; no confidence intervals. SQL SENT and ReadyForQuery exchanges are distinct, neither denotes physical RTT. Single API wall is not pure DB time. Batch intervals may overlap across workers and are not critical-path time. Drain wall is outside HTTP; SQL metrics include observed work through drain. Wait/scope rows may overlap; their counts/times are never summed as request wait totals. any_wait_requests is a boolean request-level union; wait_evidence_requests records coverage. Zero evidence on Off is expected."
    ), indent=2) + '\n')


if __name__ == '__main__':
    main()
