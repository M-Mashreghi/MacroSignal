# Command-Line Interface and Offline Demo

`macrosignal` (Typer) exposes the research pipeline.  Every stage reads the previous stage's
registered, hash-verified artifact and registers its own under `MACROSIGNAL_DATA_DIR` /
`MACROSIGNAL_REPORTS_DIR` (defaults `data/` and `reports/`, both git-ignored).

| command | stage | artifact |
|---|---|---|
| `macrosignal data build` | synthetic raw snapshot: macro releases + market research prices | `raw_snapshot` `demo_<hash>_data` |
| `macrosignal data build --source fred --series ID ...` | real FRED/ALFRED metadata and initial releases; every HTTP response persisted as a raw snapshot | `normalized` `fred_<id>_<hash>` |
| `macrosignal features build` | weekly PIT ragged-edge frame (value, `available_at`, precision, reference period, ages, stale flag) | `features` `demo_<hash>_features` |
| `macrosignal regimes fit` | yearly walk-forward 2-state HMM, fitted on history only, aligned to canonical quadrant identities, filtered probabilities for the next year, diagnostics | `model_fit` `demo_<hash>_regimes` |
| `macrosignal backtest run` | standard ablation suite (benchmarks, signal, ablations), weekly rebalancing, next-session-close execution, 5 / 15 bps cost scenarios, recorded gate inputs | `backtest` `<run_id>` + `normalized` `demo_<hash>_backtest_panels` |
| `macrosignal report build` | forecast-error records, event study, search registry and selection disclosure, research report, dashboard bundle | `report` `<run_id>.report`, `<run_id>.dashboard` |
| `macrosignal demo` | all stages in order | all of the above |
| `macrosignal dashboard` | read-only Streamlit dashboard | none (reads only) |
| `macrosignal validate` | repository integrity checks | none |

Running a stage before its inputs exist fails with exit code 1 and names the missing stage.  All
stages are deterministic in `--seed` (default 11): re-running them re-registers identical artifacts
(a no-op); the report stage re-simulates the suite and refuses to continue if it differs from the
stored backtest artifact.

## Free-research mode

The demo uses no consensus data.  Surprises are **forecast errors** against a naive model forecast
(the previous release, available before the new one), labelled `forecast_error`; no market surprise
is fabricated.  Growth and inflation are released together, so every event is flagged as
contaminated and the event study does not exclude them (stated in the report).  The search registry
records the six non-benchmark suite members as variants, selects on 2019-2021 gross Sharpe and
evaluates 2022-2023 only after the selection is frozen.

## Credentials

Only `data build --source fred` needs a key (`MACROSIGNAL_FRED_API_KEY` or `FRED_API_KEY`, in the
environment or an untracked `.env`).  Without it the command exits with code 2 before any request
and points to `macrosignal demo`.  Keys are redacted from persisted raw snapshots.

## Documented demo sequence

```bash
python -m pip install -e ".[dev]"
macrosignal validate
macrosignal demo
macrosignal dashboard
```

## Continuous integration and clean-clone reproduction (task 8.10)

`.github/workflows/ci.yml` has two jobs; neither needs secrets or network data:

* **validation, lint, types, tests** (Python 3.11 and 3.13): stdlib-only governance validation,
  editable install, `macrosignal validate`, `ruff check .`, `mypy src/macrosignal`, the PIT /
  chronology tests (`tests/pit`), the deterministic regression fixtures (`tests/regression`: the
  backtest fixture of task 6.13 and the demo reproduction fixture) and the full suite;
* **clean-clone reproduction**: a fresh checkout with every API-key variable explicitly empty checks
  that no generated artifacts are tracked, runs `macrosignal demo` into an empty workspace, then
  `python -m macrosignal.reproduce --check tests/regression/fixtures/demo_reproduction.json`.

`macrosignal.reproduce` re-runs the demo with the placeholder code commit, audits the stored
artifacts for chronology leakage (feature availability, live-regime fit cutoffs and no smoothed
states, pre-release expectations, gate inputs before decisions, execution after decisions, and the
full decision audit trail of every rebalance) and compares a rounded fingerprint (panel row counts,
regime occupancy and refit status, final gross / net NAVs and costs per strategy, report finding
counts, selected variant) with the fixture.  Any leakage or drift exits non-zero.  Intended changes
bump `DEMO_FIXTURE_VERSION` and record a new version with `--write` (which refuses to change an
existing version).
