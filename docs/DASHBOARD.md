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

## Releases, expectations and surprises (task 8.3)

Panel `releases` (`release_view.release_rows(records)`) stores each `SurpriseRecord`: release id,
family and timestamp, actual stage, initial actual and its availability, expectation type,
provider, value and availability, raw difference, units, series key, feature and status.

The *Releases & surprises* page filters by release family and shows three separate tables:
market surprise (consensus), model forecast error (labelled "not a market surprise") and proxy
surprise.  A row whose label does not match its expectation type, whose expectation was available
at or after the release, or whose missing record carries a value is refused.  Records with status
`missing_expectation` / `missing_actual` are listed in a *Missing / unmatched expectations* table
with a warning; nothing is imputed.

## Yield curve and macro transformations (task 8.4)

Panels written by `curve_view`:

* `yield_curve` (`curve_rows(batches, decision_times)`): per decision time, the latest nominal and
  real Treasury curve points knowable then, with observation date, tenor, yield, `available_at`,
  precision, a `late_day_only` flag and the raw snapshot id;
* `curve_features` (`curve_feature_rows(sets, stale_after_days=4)`): levels, spreads, slope,
  curvature and breakeven with units, observation date, availability, precision, age, stale flag,
  inputs, input snapshot ids and feature version, plus explicit missing rows with their reason;
* `transformations` (`transformation_rows(values)`): input series, transformation and formula,
  units, seasonal adjustment, frequency, lag and feature version per derived macro feature; a
  feature that mixes definitions is refused.

The *Yield curve & transformations* page states that Treasury curves are stamped at the end of their
observation day (`inferred_eod`) and so are first used by the first decision after that day's
close, warns when the displayed points are late-day only, lists stale curve features and refuses any
row whose `available_at` is after its decision time.

## Regime timeline, state alignment and transitions (task 8.5)

Panels written by `regime_view`:

* `regimes` (`regime_rows(observations)`): decision time, fit id and cutoff, probability type,
  canonical state (hard label or argmax of canonical probabilities), `p_<state>` canonical
  probabilities, alignment confidence and an `ex_post` flag for smoothed / diagnostic states.  A
  live state without a canonical identity is refused;
* `regime_refits` (`refit_rows(alignments)`): one row per raw→canonical mapping of every refit
  with status, matching distance, confidence and ambiguity;
* `regime_transitions` / `regime_states` (`diagnostic_panels(diagnostics)`): the stored
  transition matrix and per-state occupancy / duration / flags.

The *Regimes* page shows the canonical timeline and filtered probabilities from contemporaneous
states only (a live row with a later fit cutoff or a smoothed probability type is refused), the
transition matrix, state diagnostics, the mapping of a selected refit with a warning for
ambiguous / low-confidence / non-ok mappings, and smoothed probabilities in a separate section under
an "EX-POST ONLY" banner.

## Cross-asset event study (task 8.6)

Panels written by `event_view` when the run is built (the page only filters them):

* `event_meta` (`meta_row(...)`): market-data frequency (`daily` / `intraday`), price convention, CI
  level, minimum sample, bootstrap draws, seed and contamination policy;
* `event_windows` (`window_rows(windows, events)`): release id and family, event timestamp and its
  precision, release stage, surprise z and bucket, regime, contamination flag, asset, window, price
  field, status, sessions and return.  Only daily windows are accepted;
* `event_stats` (`stats_rows(rows, settings)`): `event_study` group statistics per asset and window,
  grouped by release family, surprise bucket and regime: sample size, contaminated events excluded,
  mean, median, std, bootstrap CI and small-sample flag (no CI below the minimum sample).

The *Event study* page filters by release family, surprise bucket, regime, asset and window, shows
the stored statistics with a small-sample warning and the filtered events with the number flagged as
overlapping / contaminated.  The intraday section is blocked unless `event_meta` declares intraday
market data.

## Portfolio, backtest and drawdowns (task 8.7)

Sources: the run's backtest artifact (`summary.json`, `decisions.json`) plus two panels written by
`portfolio_view`:

* `portfolio_daily` (`portfolio_daily_rows(suite)`): per strategy and session the gross and
  per-scenario net returns, costs, traded notional, rebalance flag, realized end-of-session weights
  (`w_<asset>`), gross / net NAV and drawdowns;
* `universe` (`universe_rows(universe_fn, sessions)`): the tradable universe on every date it changes
  with added / removed assets and exclusion reasons.

The *Portfolio & backtest* page shows a summary with gross and per-scenario net NAV, total cost,
turnover and rebalance count side by side for every suite member including benchmarks (a row missing
either gross or net is refused), gross-and-net equity curves and net drawdowns for selected
strategies under a chosen cost scenario, realized weights / costs / turnover on rebalance days,
target weights and per-asset score decomposition from the stored decisions, and tradable-universe
changes.

## Historical decision audit trail (task 8.8)

`audit_view.audit_record(run, strategy, decision_time)` assembles, from stored artifacts only, the
complete context of one rebalance decision: the stored decision (signal session, decision and
execution times, method, target weights, gate summary), realized pre/post-trade weights and
turnover, the execution contract and cost model from the backtest manifest, every recorded gate
input (panel `decision_inputs`: source, feature, `available_at`, precision, snapshot id, age at
decision), the macro feature snapshot stored for the last decision time at or before it, the latest
expectations / surprises released before it, the aligned contemporaneous regime (ex-post rows are
never used) and the per-asset signal decomposition.  Any input whose `available_at` is after the
decision time is listed as a violation.

The record is keyed by `(run_id, strategy, decision_time)` and `audit_hash(record)` is stable, so
the same key always reproduces the same audit.  `record_inputs(strategy, name, log, snapshot_ids)`
wraps a strategy during the research run to capture each decision's gate inputs for the
`decision_inputs` panel.  The *Decision audit* page lets the user pick a strategy and decision time
and shows all sections with the reproduction key and audit hash.
