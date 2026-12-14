"""Identical archive verification for final split-transport diagnostic."""
from pathlib import Path
src=Path(__file__).with_name('collect.py').read_text()
exec(compile(src.replace('visitweave-keycloak-latency-20261214','visitweave-keycloak-splitssh-20261214'),str(Path(__file__)), 'exec'))
