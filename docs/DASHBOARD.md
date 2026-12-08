# Dashboard

The MacroSignal dashboard is a **read-only** Streamlit view over immutable, completed research
runs.  It never fetches external data, never recomputes research and never writes files.

```bash
macrosignal dashboard                     # or
streamlit run src/macrosignal/dashboard/app.py
```

Runs are discovered from the artifact registry under `MACROSIGNAL_DATA_DIR` /
`MACROSIGNAL_REPORTS_DIR` (defaults `data/` and `reports/`).

## Foundation and run selector (task 8.1)

* `macrosignal.dashboard.bundle.write_dashboard_bundle(registry, run, panels, created_at=)` is
  called by research code once a run completes.  It registers a `report` artifact
  `<run_id>.dashboard` containing `run.json` (the `ResearchRun`), `bundle.json` (panel names, row
  counts and hashes) and `panels/<name>.json`.  Every panel row carries the run id; rows from
  another run are refused.
* `macrosignal.dashboard.store.RunStore(registry)` lists runs (backtest and dashboard artifacts
  grouped by run id, newest first) with per-artifact hash verification.  `load(run_id)` returns a
  `LoadedRun` that reads only verified artifacts: content of an artifact whose hash does not match
  the registry raises `RunIntegrityError` and the selector labels the run `INTEGRITY FAIL`.
* `macrosignal.dashboard.app` shows a run selector in the sidebar, a page selector, and the
  *Overview* page with run id, snapshot id, protocol, code commit, seed, search registry id,
  per-slot config hashes, panels and per-artifact integrity status.

## Macro snapshot and ragged-edge freshness (task 8.2)

Panel `macro_snapshot` (`macro_view.macro_snapshot_rows(frame)`) stores every cell of the run's
point-in-time `AsOfFeatureFrame`: decision time, feature, value, `available_at`, availability
precision, reference period, age since availability (days), age since reference period, stale flag
and whether the value was updated since the previous decision time.

The *Macro snapshot* page lets the user pick an as-of date.  It resolves to the last stored
decision time at or before that date (never a later one) and shows exactly the cells stored for
it, re-checking `available_at <= as_of` for every cell.  There is no code path to current or
revised data.  A freshness summary shows feature count, stale features, counts by availability
precision, maximum age and updated features; a per-feature history shows value, age and stale flag
over time.
