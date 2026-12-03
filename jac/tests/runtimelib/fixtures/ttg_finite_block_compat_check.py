"""DB-free byte/value comparison against a copied pre-change compiler source."""
import argparse
import importlib
import json
import sys
from pathlib import Path
from uuid import UUID

import jaclang
import jaclang.sql as q
from jaclang.runtime.ttg_fusion_sql import compile_finite_pair, compile_fused_region
from tests.runtimelib.fixtures.ttg_profile_fusion_contracts import (
    profile_linear_contract, profile_pair_contract,
)


def signature(compiled):
    return dict(sql=compiled.sql, params=compiled.params,
                slots=[(name, dtype.name, dtype.nullable) for name, dtype in compiled.slots],
                nonnegative_slots=compiled.nonnegative_slots)


def run(baseline, output):
    baseline, output = Path(baseline).resolve(), Path(output).resolve()
    assert baseline.is_file() and not output.exists()
    assert sys._is_gil_enabled() is False
    sys.path.insert(0, str(baseline.parent))
    old = importlib.import_module(baseline.stem)
    checks = []
    actor = dict(uuid=q.slot('actor_uuid', q.uuid_type()),
                 text=q.slot('actor_text', q.text_type()))
    for acl in (None, actor):
        for limit in (1, 2048):
            contract = profile_pair_contract()
            actual = compile_finite_pair(contract, acl, limit)
            prior = old.compile_finite_pair(contract, acl, limit)
            assert signature(actual) == signature(prior)
            values = dict(pair_origin_0=UUID(int=1), pair_origin_1=UUID(int=2))
            if acl is not None:
                values.update(actor_uuid=UUID(int=900), actor_text=str(UUID(int=900)))
            assert signature(actual.bind(values)) == signature(prior.bind(values))
            checks.append(dict(kind='pair', ACL=acl is not None, limit=limit,
                               SQL_bytes_equal=True, params_slots_bound_values_equal=True))
    for cutoff in (False, True):
        for template in (False, True):
            actual = compile_fused_region(profile_linear_contract(), [UUID(int=1)],
                                           None, 2048, template, cutoff)
            prior = old.compile_fused_region(profile_linear_contract(), [UUID(int=1)],
                                             None, 2048, template, cutoff)
            assert signature(actual) == signature(prior)
            checks.append(dict(kind='linear', template=template, cutoff=cutoff,
                               SQL_bytes_equal=True, params_slots_equal=True))
    for template in (False, True):
        actual = compile_fused_region(profile_pair_contract(), [UUID(int=1), UUID(int=2)],
                                       None, 2048, template)
        prior = old.compile_fused_region(profile_pair_contract(), [UUID(int=1), UUID(int=2)],
                                         None, 2048, template)
        assert signature(actual) == signature(prior)
        checks.append(dict(kind='existing_batch', template=template, SQL_bytes_equal=True))
    result = dict(passed=True, checks=checks, baseline=str(baseline),
                  scope='DB-free actual compiled artifacts; no PG/native worker execution')
    output.write_text(json.dumps(result, indent=2) + '\n')
    print(json.dumps(dict(passed=True, checks=len(checks), output=str(output))), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--baseline', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    run(args.baseline, args.output)
