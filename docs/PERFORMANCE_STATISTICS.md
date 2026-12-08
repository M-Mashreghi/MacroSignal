
# Performance Statistics

## Core Metrics

- CAGR / annualized return,
- annualized volatility,
- Sharpe,
- Sortino where useful,
- max drawdown,
- Calmar,
- turnover,
- average gross/net exposure,
- hit rate where meaningful.

## Sharpe

The risk-free assumption must be explicit.

Report:
- gross Sharpe,
- net Sharpe.

## Uncertainty

For strategy comparison, support dependence-aware methods where appropriate:
- block bootstrap,
- bootstrap confidence intervals,
- Newey-West / HAC for relevant regressions.

## Search Bias

When many strategies are tried:
- report search breadth,
- include a selection-bias discussion,
- optionally compute probabilistic/deflated Sharpe diagnostics when assumptions are documented.

Do not present one optimized Sharpe as if it came from a single pre-specified
strategy.

## Regime Metrics

Include:
- return by regime,
- volatility by regime,
- time spent in regime,
- transitions,
- sample size.

## Metrics Suite (Task 7.1)

`macrosignal.evaluation.metrics.compute_metrics(returns, risk_free)` computes
total return, geometric CAGR, annualized volatility, Sharpe and Sortino on
excess returns over the given risk-free series, max drawdown, Calmar and hit
rate (252 periods per year by default; undefined ratios are `None`, never
infinite). A session without a risk-free value raises - zero is never assumed.
`strategy_metrics(result, risk_free_series, RiskFreeSpec)` evaluates a
`SimulationResult` over its holding periods (the first simulated session has
no holding period and is excluded), refuses a risk-free series whose mode or
series id differs from the declared spec, and reports gross and every net
cost scenario separately plus `TradingMetrics` (rebalance count, mean turnover
per rebalance, annual turnover, mean / max gross exposure, mean net exposure
and mean cash weight).

## Drawdown, Tail Risk & Exposure (Task 7.2)

`macrosignal.evaluation.risk` works on the same holding-period series as the
metrics suite. `drawdown_episodes(returns)` lists every peak / trough /
recovery episode (depth, sessions to trough, to recovery, total duration;
unrecovered episodes have `recovery=None`). `tail_risk(returns, levels)` gives
historical VaR and expected shortfall (losses positive), worst session,
skewness and excess kurtosis (at least 20 periods). `exposure_series(result)`
gives per-session gross / net exposure, cash weight, position count, largest
weight and Herfindahl concentration of the holdings carried into the session.
`risk_report(result, scenario)` bundles these for gross or a net cost
scenario into a JSON-serializable `RiskReport` for the dashboard and report.

## Regime-Conditioned Attribution (Task 7.3)

`macrosignal.evaluation.regime_attribution.regime_attribution(returns, states,
resolver)` assigns each holding-period session the canonical regime known at
the previous session's close (when its holdings were set; `unknown` before the
first observation) and reports, per regime and per `high` / `low` confidence
bucket (dominant canonical probability times alignment confidence, threshold
0.6 by default): sessions, time share, mean / annualized return, annualized
volatility, compounded return and additive log-return contribution (the
contributions sum to the total log return), with a `small_sample` flag below
`min_sessions`. Unaligned raw state ids are refused. Diagnostic / smoothed
states raise `LiveStateError` unless `diagnostic=True`, which labels the
whole attribution as ex-post.

## Signal Component Attribution (Task 7.4)

`macrosignal.evaluation.component_attribution.component_attribution(result,
returns)` uses transparent score-share attribution: each holding session's
asset contribution `w_a r_a` is split across regime / surprise / trend in
proportion to the weighted component scores stored by the decision that set
the holdings (`<component>_weighted / total`); cash earns `cash`, positions
without a positive total score are `unexplained`, and the parts add up to the
gross return in every session (checked). Score shares describe what drove the
positions, not causal effects, so `ablation_deltas(full, {no_regime, ...})`
reports the gross / net final-NAV change when each component is removed, on
identical chronology.

## Dependence-Aware Inference (Task 7.5)

`macrosignal.evaluation.inference` provides: `block_bootstrap_ci(x, stat)`
(circular moving-block bootstrap percentile CI, fixed seed, block length
`ceil(n^(1/3))` by default); `compare_returns(a, b)` (paired strategy vs
benchmark comparison on identical sessions: annualized mean difference and
Sharpe difference with block-bootstrap CIs and two-sided bootstrap p-values,
both series resampled with the same blocks); `newey_west_mean(x, lags)` (HAC
standard error and t-stat of a mean, Bartlett kernel, lags
`floor(4 (n/100)^(2/9))` by default); and `hac_regression(y, {name: x})`
(OLS with Newey-West covariance). Every result reports the sample count,
block length / lags, seed and a plain-language assumptions statement,
including that p-values are not adjusted for strategy search.

## Transaction-Cost Sensitivity (Task 7.6)

`macrosignal.evaluation.cost_sensitivity.cost_sensitivity(result, risk_free,
grid_bps, benchmark)` re-prices one fixed weight path (weights never depend
on costs) under uniform costs `net = gross - traded * bps / 1e4`, so the
strategy is never re-run or re-tuned per cost level. It reports gross, the
run's declared scenarios and a bps grid (annualized net return, net Sharpe
over the declared risk-free series, total return, degradation versus gross)
next to annual turnover, plus the breakeven uniform cost at which mean net
excess return reaches zero and, optionally, at which it matches a benchmark's
declared net scenario.

## Subperiod & Crisis Robustness (Task 7.7)

Partitions are pre-specified in `configs/evaluation/subperiods_v1.yaml`
(decade subperiods and named, non-overlapping crisis windows such as `gfc`,
`covid` and `inflation_2022`, with `registered_at`); changes require a new
version. `macrosignal.evaluation.subperiods.subperiod_analysis(returns,
risk_free, spec, frozen_before=...)` refuses partitions registered after
`frozen_before` and reports, per subperiod, crisis episode and pooled
`crisis` / `non_crisis` partition: sessions, annualized return and volatility,
Sharpe, max drawdown and share of the total log return. It records the spec
hash and flags `concentrated` results when one calendar year or crisis
episode contributes more than half of a positive total, alongside the
annualized return excluding the best year.

## Asset-Universe Ablation (Task 7.8)

`macrosignal.evaluation.universe_ablation.ablated_universe(base, removed)`
derives, on every session, the lifecycle-aware tradable universe minus the
removed assets (excluded with the new `ExclusionReason.ABLATED`); every other
asset keeps its real tradable window, so nothing is backfilled.
`universe_ablation(make_simulator, base_universe, groups, members, start,
end, risk_free)` re-runs each strategy with one asset group removed at a time
on otherwise identical settings and reports annualized return, Sharpe and
final NAV against the full-universe run, flagging
`single_asset_dependence` when removing one group flips a positive return
negative or cuts it by more than half.

## Alternative regime-model comparison (task 7.9)

`macrosignal.evaluation.regime_comparison.compare_regime_models(frame, folds, config)` compares
four regime approaches on the **same** `ChronoSplit` folds (each fold must have a validation range):

| model | states used | identity handling |
|---|---|---|
| `rule` | quadrant rule, expanding thresholds from earlier decision times only | canonical by construction, no fit |
| `gmm` | mixture posterior, argmax | aligned to canonical quadrant identities after every refit |
| `hmm` | **filtered** probabilities, argmax (smoothed never used) | aligned the same way |
| `factor` | standardized features reconstructed from the first *k* training-window PCs, quadrant at 0 | sign-invariant, no alignment needed |

Per fold every fitted model is fitted twice on history only: a selection fit with cutoff at the
end of training (labels the validation range) and a test fit with cutoff at `fit_cutoff`
(end of validation; labels the test range).  GMM/HMM canonical identities are bootstrapped from
the first fit and rolled forward; a refit whose alignment is not `ok` contributes no labels
(`excluded_alignment`).

Reported per model and segment: coverage, occupancy, spells, mean spell duration, switch rate,
refit counts by alignment status, min/mean mapping confidence, an optional user score, and a
pairwise label-agreement matrix.  Every refit is listed with its cutoff, status and raw→canonical
mapping.

Selection (`ComparisonSelectionPolicy`: min coverage, min mean duration, max ambiguous refits,
criterion `mean_duration` or `score`) uses validation statistics only.  The choice and a hash of
the validation table (`selection_hash`) are frozen before test statistics are computed; changing
only test ranges leaves both unchanged (tested).  Test results are reported for every model and
never feed back into the choice.

## Variant search audit trail (task 7.10)

`macrosignal.evaluation.search_registry.SearchRegistry(registry_id, selection_metric=, direction=,
protocol_id=, created_at=)` is the audit trail of every configuration tried.

* `register(family, params, dimensions, registered_at=)` - every parameter must be tagged with a
  `SearchDimension` (`model`, `horizon`, `signal_weight`, `decay`, `universe`, `portfolio`,
  `cost`, `feature`, `other`).  The variant id is a hash of family + params, so re-registering is
  a no-op.
* `record(variant_id, "train" | "validation", value, ...)` stores the selection metric (or a named
  metric) with optional split-plan hash and run id.  Unregistered variants are refused.
* `freeze_selection(...)` picks the best validation value (or an explicit registered variant with a
  validation result) and stores the rationale, the number of candidates and a hash of all
  validation values.  After the freeze no train/validation results or new variants are accepted.
* `record_test(...)` is accepted only after the freeze and never changes the selection.
* Registering or reselecting after test values were seen raises `SearchProtocolError`.  The only
  way around is `reopen(reason, at=)`, which is stored permanently and marks the registry
  `test_contaminated`; reports must disclose it (task 7.11).

`summary()` lists the search breadth (variants per family, distinct values per dimension, number
of test evaluations, reopen count).  `to_record()` is the `search_registry` mapping that
`write_backtest` embeds in the backtest manifest; `save`/`load` round-trip canonical JSON with an
unchanged `registry_hash`.

## Selection-bias disclosure and deflated Sharpe (task 7.11)

`macrosignal.evaluation.selection_bias`:

* `selection_disclosure(registry, deflated=None)` writes plain-language lines from the search
  registry: variants per family, every varied parameter with its dimension and number of values,
  the selection metric (validation only), the frozen selection and its candidate count, whether and
  how often the test segment was evaluated, and an explicit statement that the best result of a
  search is biased upward.  A search reopened after test results produces a warning that test
  performance is not out-of-sample.
* `headline_sharpe(sharpe, disclosure)` is the only helper that formats a "best Sharpe" sentence.
  It always names the number of registered variants and the selection metric, adds the DSR when
  available and the contamination flag when set, and refuses to run without a frozen selection.
* Optional statistics (Bailey & López de Prado): `probabilistic_sharpe_ratio` (PSR against a
  per-period benchmark Sharpe, using sample skewness and non-excess kurtosis),
  `expected_max_sharpe(n_trials, variance)` and `deflated_sharpe_ratio` (PSR against the expected
  maximum Sharpe of the search; trial Sharpe variance is given directly or computed from the trial
  Sharpe ratios).  Documented assumptions travel with every result: stationary, serially
  independent returns; `n_trials` counts effectively independent trials (a smaller value than the
  registered count must be justified and is disclosed); per-period Sharpe inside the formulas.
  Fewer than 60 observations (default) or zero variance withholds the diagnostic.

## Reproducible research report builder (task 7.12)

`macrosignal.reporting.report.build_report(inputs, out_dir)` lays out already-computed results
(it computes no statistics) into:

```text
<out_dir>/report.md           sections below, in fixed order
<out_dir>/report.json         metadata + report_hash
<out_dir>/tables/<name>.csv   every table
<out_dir>/figures/<name>.svg  every figure (dependency-free, deterministic SVG)
```

Sections: data integrity and provenance (source table: source, series id, snapshot id,
availability precision, retrieval time, licence note), point-in-time methodology (the availability
rule plus every PIT check passed in), regimes, event studies, backtests, robustness, selection bias,
null and negative results, limitations.

Rules: each content section (data integrity, regimes, event studies, backtests, robustness) needs a
table, figure or finding, or an explicit `skipped` reason.  Null, negative and inconclusive findings
are always copied into the *Null and negative results* section.  Any table with a Sharpe column
requires a `SelectionDisclosure` whose registry id equals the run's `search_registry_id`.  A failed
PIT check blocks the report.  `report.json` stores run id, run-manifest hash, snapshot id, protocol,
code commit, seed, per-slot config hashes, search registry id/hash/summary, sources, PIT checks,
skipped sections, finding counts and the hash of every written file; identical inputs give
byte-identical output and the same `report_hash`.
