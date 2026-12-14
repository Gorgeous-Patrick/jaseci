"""Actual unchanged Atlas source admission with the candidate compiler."""
import argparse
import hashlib
import json
from pathlib import Path
from jaclang.compiler.driver.program import JacProgram
from jaclang.compiler.frontend import unitree as u
from jaclang.runtime.ttg_dependencies import compile_checkpoint_plan
from jaclang.runtime.ttg_visit_dependencies import compile_visit_certificate

p=argparse.ArgumentParser();p.add_argument('--output',type=Path,required=True);args=p.parse_args()
root=Path(__file__).resolve().parents[2]
source=root/'jaseci_external_tools/conditional_business_suite/atlas_lineage/app/server.jac'
program=JacProgram();module=program.compile(str(source),no_cgen=True)
assert not program.errors_had,[str(x) for x in program.errors_had]
rows=[]
for name in ('AtlasLineageCollect','AtlasLineageRead'):
    arch=next(a for a in module.get_all_sub_nodes(u.Archetype) if a.name.value==name)
    d=[];cert=compile_visit_certificate(arch,d);plan=compile_checkpoint_plan(arch)
    row=dict(walker=name,diagnostics=d,certificate=cert,plan=plan)
    rows.append(row)
    if name=='AtlasLineageCollect':
        assert cert is not None,d
        assert not cert['conditional'] and len(cert['edge_handlers'])==2
        assert len(plan['access_plan']['sql_blocks'])==1
        assert not plan['access_plan']['sql_regions']
args.output.parent.mkdir(parents=True,exist_ok=True)
args.output.write_text(json.dumps(dict(passed=True,source=str(source),
    source_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),walkers=rows),indent=2)+'\n')
print(json.dumps(dict(passed=True,collector_blocks=1,collector_regions=0,output=str(args.output))))
