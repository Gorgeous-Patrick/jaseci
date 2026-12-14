"""Post-firewall fresh direct-TCP attempt, old failed plan-v1 preserved."""
from pathlib import Path
src=Path(__file__).with_name('collect.py').read_text().replace('visitweave-keycloak-latency-20261214','visitweave-keycloak-direct-20261214')
src=src.replace('plan-v1/plan.json','plan-v2/plan.json').replace("out=E/'analysis-v1'", "out=E/'analysis-v2'")
src=src.replace("assert d['tunnel_exit'] is not None", "assert d['tunnel_exit'] is None")
exec(compile(src,str(Path(__file__)), 'exec'))
