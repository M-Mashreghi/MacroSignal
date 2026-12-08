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
