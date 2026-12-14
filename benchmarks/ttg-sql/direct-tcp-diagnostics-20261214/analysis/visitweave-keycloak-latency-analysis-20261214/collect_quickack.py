"""Same post-stop audit/reducer, new explicitly bound diagnostic namespace."""
from pathlib import Path
src=Path(__file__).with_name('collect.py').read_text()
assert 'visitweave-keycloak-latency-20261214' in src
exec(compile(src.replace('visitweave-keycloak-latency-20261214','visitweave-keycloak-quickack-20261214'),str(Path(__file__)), 'exec'))
