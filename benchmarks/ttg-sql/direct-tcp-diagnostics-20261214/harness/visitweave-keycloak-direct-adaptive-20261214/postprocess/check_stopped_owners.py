"""After suite stop only: read status of the plan-declared explicitly owned PG instances."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import time


def ref(path):
    path = Path(path).resolve()
    return dict(path=str(path), sha256=hashlib.sha256(path.read_bytes()).hexdigest())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    assert not args.output.exists()
    plan = json.loads(args.plan.read_text())
    assert plan['study'] == 'visitweave-keycloak-direct-adaptive-20261214'
    root = Path(plan['output'])
    suite = json.loads((root / 'suite-index.json').read_text())
    assert suite['passed'] and suite['source_after_passed'] and suite['finished'] <= time.time()
    repo = Path(__file__).resolve().parents[3]
    sys.path.insert(0, str(repo / 'reproduction/visitweave-keycloak-direct-adaptive-20261214'))
    from remote_owned import Remote
    rows = []
    for case in plan['cases']:
        directory = root / case['app'] / 'remote'
        remote = Remote(directory)
        state = remote.rpc('status', record=False)
        assert state['pg_status'] == 3 and not state['pidfile_exists'], case['app']
        rows.append(dict(app=case['app'], reservation=ref(directory / 'reservation.json'), state=state))
        print(json.dumps(dict(app=case['app'], stopped=True)), flush=True)
    assert len(rows) == len(plan['cases'])
    with args.output.open('x') as stream:
        json.dump(dict(passed=True, captured=time.time(), owners=rows, plan=ref(args.plan), source=ref(__file__)), stream, indent=2)
        stream.write('\n')


if __name__ == '__main__':
    main()
