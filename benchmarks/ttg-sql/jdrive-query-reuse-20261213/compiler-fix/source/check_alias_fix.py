"""Compile actual JDrive and test its produced block's binding, without DB access."""
import hashlib
import json
from pathlib import Path
from uuid import UUID

from jaclang.compiler.driver.program import JacProgram
from jaclang.compiler.frontend import unitree as u
from jaclang.runtime.ttg_dependencies import compile_checkpoint_plan
from jaclang.runtime.ttg_output_tree import compile_effect_certificate
from jaclang.runtime.ttg_sqlblock import BlockBindings, BlockMember, SQLBlockTemplate

root = Path(__file__).resolve().parents[2]
source = root / 'JDrive/server.jac'
program = JacProgram()
module = program.compile(str(source), no_cgen=True)
assert not program.errors_had, [str(e) for e in program.errors_had]
arch = next(a for a in module.get_all_sub_nodes(u.Archetype) if a.name.value == 'VisibleFolderTree')
certificate = compile_effect_certificate(arch)
assert certificate and certificate['kind'] == 'output_tree'
plan = compile_checkpoint_plan(arch)
blocks = plan['access_plan']['sql_blocks']
assert len(blocks) == 1
block = next(iter(blocks.values()))
assert block['kind'] == 'output_tree' and block['certificate_key']
assert len(block['members']) == 1
assert block['members'][0]['line'] == 56
assert compile_checkpoint_plan(arch)['access_plan']['sql_blocks'] == blocks
regions = plan['interability_regions']['regions']
tree = next(iter(regions.values()))
assert 'WITH RECURSIVE' in tree['templates']['open']['sql']
assert tree['predicates'] == [['trashed', '==', False]]
template = SQLBlockTemplate(block['source_key'], block['block_id'],
    tuple(BlockMember(m['member_id'], m['native_shape_key'], m['required']) for m in block['members']),
    block['kind'], block['certificate_key'])
registry = BlockBindings(); epoch = object()
bound = [registry.bind(template, UUID(int=i), UUID(int=99), epoch, 'smoke-scope') for i in (1,2,3)]
assert len({b.instance_id for b in bound}) == 1
for i, b in enumerate(bound, 1): registry.record_activation(b, UUID(int=i), template.member_ids)
result = {'passed': True, 'scope': 'Actual source compile plus synthetic three-origin registry check; no business/DB/performance execution',
    'source': [{'path': str(p), 'sha256': hashlib.sha256(p.read_bytes()).hexdigest()}
               for p in (source, source.with_name('server.impl.jac'))],
    'certificate': certificate, 'catalog': blocks,
    'recursive_id_sql': tree['templates']['open'],
    'synthetic_registry': registry.snapshot(), 'native_business_runs': 0}
print(json.dumps(result, indent=2))
