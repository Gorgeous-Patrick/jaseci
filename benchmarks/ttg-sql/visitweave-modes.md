# VisitWeave mode compatibility check

The December 28 artifact used four configuration files. The research branch
can select the same run options with one key, for example
`[run]` followed by `visitweave = "adaptive"`. The
[configuration reference](../../jac/jaclang/cli/docs/reference/config/index.md#visitweave-research-modes)
lists the accepted values.

The single key selects the Jac settings. Retain the official process launcher
for the post4 and Atlas hooks, unnamed statements, packed wire path, Base-only
pair reader, and read-only root transaction handling. No application should
set those switches. A mode change needs a new process because the installers
are process-wide. Keep the same database, actor, inputs and cache policy.

## Isolating the configuration change

The research branch and the archived runtime differ in PgWire, ACL handling
and recursive SQL. To isolate the parser, the December 29 check used a fresh
copy of [the artifact](https://github.com/Gorgeous-Patrick/VLDB2027-Artifacts/tree/5886a391a890ece4e15cfaf56694a8e8c03a6f86)
with only the two configuration sources and the four mode files replaced.
The development branch also aligns its background submission ceiling and
recursive helper frontier with the archive (16,384 plus a one-row overflow
probe for the frontier). These were already the archived values. Larger
frontiers can change execution relative to the old development cap of 2,048.
Other query-specific limits remain intact.

To repeat, make a **disposable** copy of the artifact at the linked revision.
Follow its README to verify the pristine files, install the isolated Jac
environment and install the JS dependencies. From the copy's root, set
`DEV` to this development checkout and use the same PG_BIN as in the README.
The commands below change the copy. Do not run them in the original checkout.

```sh
set -eu
export XDG_CACHE_HOME="$PWD/.build/mode-check"
for file in jac/jaclang/project/config.jac jac/jaclang/project/impl/config.impl.jac
do
    cp "$DEV/$file" "$file"
done
.venv-ft/bin/python -I -B - <<'PY'
from dataclasses import asdict
from pathlib import Path
from jaclang.project.config import JacConfig

for arm, mode in [
    ("off", "off"), ("base-wait", "base"),
    ("adaptive-wait", "adaptive"), ("adaptive-one-wait", "assume_one")
]:
    path = Path("experiments/modes") / (arm + ".toml")
    old = asdict(JacConfig.load(path).run)
    short = f'[run]\nvisitweave = "{mode}"\n'
    new = asdict(JacConfig.from_toml_str(short).run)
    assert old.pop("visitweave") == "" and new.pop("visitweave") == mode
    assert old == new
    path.write_text(short)
PY
.venv-ft/bin/python -I -B scripts/catalog.py
.venv-ft/bin/python -I -B scripts/matrix.py > out/mode-check.log
python3 -B scripts/collect_checks.py "$(head -n 1 out/mode-check.log)" --output out/observed.json
cmp docs/checks.json out/observed.json
```

The original checksum lists remain intact as reference identifiers. After
substitution the source tree deliberately differs from those lists. The
comparison above checks the recorded workflow observations only. It does
not verify the identity of the substituted sources.

All 33 pre-existing run fields matched in each mode. All 21 application
catalog summaries matched. The 84 Jac and 63 JS runs passed the application
oracles, covering 434 operations including both write/reset workflows.
The combined receipts matched the release. These selected-component checks
do not establish equal elapsed times, protocol counts or performance on
a larger frontier.
