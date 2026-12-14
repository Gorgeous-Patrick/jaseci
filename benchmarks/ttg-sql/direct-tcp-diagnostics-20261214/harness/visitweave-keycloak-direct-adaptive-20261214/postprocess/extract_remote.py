"""Post-stop, read-only reduction of owned archives; no extraction or DB access."""
import hashlib
import json
import os
from pathlib import Path
import sys
import tarfile
import uuid

STUDY = 'visitweave-keycloak-direct-adaptive-20261214'


def main():
    for row in json.load(sys.stdin):
        ref = row['summary_archive']
        archive = ref['archive']
        owner = archive['owner']
        assert str(uuid.UUID(owner)) == owner
        root = Path.home() / '.local/share' / (STUDY + '-' + owner[:8])
        assert not root.is_symlink()
        meta = json.loads((root / 'owner.json').read_text())
        assert (meta['owner'], meta['root'], meta['uid'], meta['study']) == (owner, str(root), os.getuid(), STUDY)
        path = Path(archive['remote_path'])
        assert path.parent == root / 'archives' and not path.is_symlink()
        assert path.stat().st_size == archive['bytes']
        digest = hashlib.sha256()
        with path.open('rb') as stream:
            for block in iter(lambda: stream.read(1024**2), b''):
                digest.update(block)
        assert digest.hexdigest() == archive['sha256']
        with tarfile.open(path, 'r:gz') as tar:
            matches = [m for m in tar.getmembers() if m.name == ref['member']]
            assert len(matches) == 1
            member = matches[0]
            assert member.isfile() and member.size == ref['bytes'] and member.size < 512 * 1024**2
            raw = tar.extractfile(member).read()
            assert hashlib.sha256(raw).hexdigest() == ref['sha256']
        value = json.loads(raw)
        assert value['passed'] and value['native_and_physical_oracles_passed']
        assert value['cell'] == row['cell'] and not value['cleanup_errors']
        requests = [q for w in value['workflows'] for q in w['business_requests']]
        ids = [q['request_id'] for q in requests]
        assert len(ids) == len(set(ids))
        assert all(q['business_oracle_passed'] and q['post_response_drain']['pending'] == 0 for q in requests)
        metrics = value['business_request_metrics']
        assert len(metrics) == len(ids) and {m['request'] for m in metrics} == set(ids)
        assert all(str(m['server_generation']) == '2' for m in metrics)
        roles = value['request_role_counts']
        assert all(r['request_id'] in ids for r in roles)
        for metric in metrics:
            selected = [r['counts'] for r in roles if r['request_id'] == metric['request']]
            assert sum(r.get('SENT', 0) for r in selected) == metric['SQL_observed_sent']
            assert sum(r.get('Ready', 0) for r in selected) == metric['actual_Ready_cycles']
        print(json.dumps(dict(app=row['app'], stage=row['stage'], cell=row['cell'],
            summary_archive=ref, workflows=value['workflows'], business_request_metrics=metrics,
            request_role_counts=roles, block_wait_evidence=value['block_wait_evidence'],
            mechanism=value['mechanism'])), flush=True)


if __name__ == '__main__':
    main()
