from pathlib import Path
src=Path(__file__).with_name('analyze.py').read_text().replace('visitweave-keycloak-latency-20261214','visitweave-keycloak-direct-20261214').replace('/analysis-v1','/analysis-v2')
exec(compile(src,str(Path(__file__)), 'exec'))
