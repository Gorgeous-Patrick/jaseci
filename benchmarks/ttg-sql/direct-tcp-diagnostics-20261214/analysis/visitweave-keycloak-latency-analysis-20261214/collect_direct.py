"""Post-stop direct-TCP capture audit. No data path SSH tunnel may exist."""
from pathlib import Path
src=Path(__file__).with_name('collect.py').read_text().replace('visitweave-keycloak-latency-20261214','visitweave-keycloak-direct-20261214')
src=src.replace("assert d['tunnel_exit'] is not None", "assert d['tunnel_exit'] is None")
exec(compile(src,str(Path(__file__)), 'exec'))
