# Release Checklist

Use this list for every tagged release.  Nothing here rewrites history: releases are annotated
tags on an existing, CI-green commit of `main`.

## 1. Secrets, data licensing and assets

`macrosignal validate` (run in CI) blocks a release when:

- a secret-prone file (`.env`, keys, credentials) is tracked, a tracked text file contains a
  credential-like assignment, or `.env.example` holds a non-empty secret;
- anything other than `.gitkeep` is tracked under `data/` or `reports/` (raw snapshots, normalized
  data, PIT snapshots, model fits, backtests and reports are local artifacts);
- a CSV with the consensus import schema is tracked outside `examples/` / `tests/fixtures/`, or a
  fixture there has more than 50 rows (only small synthetic templates may be committed; no
  proprietary consensus history);
- a tracked file exceeds 1 MiB;
- a binary / media asset (image, font, PDF, spreadsheet, binary data) is not listed with its source
  and licence in [ASSET_LICENSES.md](ASSET_LICENSES.md).

It warns when there is no `LICENSE` file.  The code is licensed under MIT ([LICENSE](../LICENSE));
the MIT licence covers the code only, not data from external sources.

Manual checks before tagging:

- [ ] `git log --all --name-only --format= | sort -u` shows no `.env`, key or credential files;
- [ ] no API key appears in `git log --all -p` (search for the key prefixes you use);
- [ ] official-source caches follow [DATA_LICENSE_POLICY.md](DATA_LICENSE_POLICY.md) (nothing raw
      is committed; attribution stays in artifact metadata);
- [ ] the demo market data are synthetic and labelled as such everywhere they appear.

## 2. Clean setup, demo and documentation

- [ ] CI is green on the release commit (both jobs: Python 3.11 / 3.13 tests and the key-free
      clean-clone reproduction);
- [ ] locally from a fresh clone:

  ```bash
  git clone <repo> macrosignal-release && cd macrosignal-release
  python -m venv .venv && . .venv/bin/activate
  python -m pip install -e ".[dev]"
  macrosignal validate
  macrosignal demo
  python -m macrosignal.reproduce --check tests/regression/fixtures/demo_reproduction.json
  macrosignal dashboard
  ```

- [ ] every dashboard page opens on the demo run (Overview, Macro snapshot, Releases & surprises,
      Yield curve & transformations, Regimes, Event study, Portfolio & backtest, Decision audit);
      the integration test `tests/integration/test_cli_pipeline.py` checks this headlessly;
- [ ] `docs/TASKS.md` and `docs/PROJECT_PHASES_AND_TASKS.md` show every task complete with its
      commit hash; README, [CLI.md](CLI.md) and [DASHBOARD.md](DASHBOARD.md) match the commands.

## 3. README screenshots and results

Screenshots are optional.  If added, capture them from the dashboard running on the **synthetic**
demo, store them under `docs/images/`, list each path in [ASSET_LICENSES.md](ASSET_LICENSES.md)
(own capture, project licence) and caption them "synthetic demo data".

- [ ] Overview page (run id, config hashes, integrity status);
- [ ] Macro snapshot (ragged-edge ages, stale flags, availability precision);
- [ ] Regimes (canonical timeline, transition matrix, ex-post banner for smoothed states);
- [ ] Portfolio & backtest (gross and net equity curves with benchmarks, drawdowns);
- [ ] Decision audit (one rebalance with inputs, regime, signals, weights and execution policy).

Results to quote in the README, always with their context:

- [ ] the demo report's backtest tables (gross and net, base and stressed costs, benchmarks);
- [ ] the selection-bias disclosure (number of variants, validation-only selection, test untouched);
- [ ] null / negative findings and the limitations section;
- [ ] a clear statement that demo results are synthetic and carry no economic meaning.

## 4. Tag and release (no history rewriting)

```bash
git checkout main && git pull --ff-only
git status --short                     # must be empty
git tag -a v1.0.0 -m "MacroSignal v1.0.0"
git push origin v1.0.0
gh release create v1.0.0 --title "MacroSignal v1.0.0" --notes-file <notes.md>
```

Never move, delete or re-push an existing tag, never force-push `main`, and never amend or rebase
published commits.  A fix after tagging is a new commit and a new patch tag (for example `v1.0.1`).
