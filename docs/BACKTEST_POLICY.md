
# Backtest Policy

## Splits

Use:
- expanding-window walk-forward,
- rolling-window walk-forward.

Never random train/test splits for strategy evaluation.

## Required Timeline

Every decision has:

```text
latest_input_time
signal_time
decision_time
execution_time
mark_time
```

## Availability Gate

Before every decision:

```text
max(required_input.available_at) <= decision_time
```

Violation blocks the run.

## Asset Lifecycle Gate

Before assigning a weight:

```text
first_tradable_date <= execution_date <= last_tradable_date
```

Do not backfill instruments before inception.

## Execution

Use a named execution preset from
`RETURN_AND_EXECUTION_CONTRACT.md`.

## Returns

The backtest declares:
- research return convention,
- execution field,
- corporate-action adjustment,
- cash return.

## Costs

Report:
- gross,
- base-cost net,
- stressed-cost net.

## Hyperparameters

Tune on training/validation only.

Final test period remains untouched by selection.

## Benchmarks

At minimum:
- equal weight,
- static diversified allocation,
- volatility-targeted baseline,
- no-regime ablation,
- no-surprise ablation.

## Metrics

Use `PERFORMANCE_STATISTICS.md`.

## Search Registry

Every tried configuration is recorded.

No "best Sharpe" without search-context disclosure.

## Session Resolver (Task 6.1)

`macrosignal.backtest.sessions.SessionResolver(UsTradingCalendar())` is the
only source of trading sessions in a backtest; it refuses any other calendar
type (`CalendarKindError`), so macro release calendars (BLS, BEA, FOMC) stay
separate from the market calendar. It rolls dates over weekends / holidays
(`session_on_or_after`, `session_on_or_before`), moves between sessions
(`next_session`, `previous_session`, `offset`) and resolves instants in
exchange time: `last_closed_session(t)` (latest session whose close is at or
before `t`), `first_open_after(t)` and `first_close_after(t)` (first session
whose open / close is strictly after `t`). Early closes (13:00 ET) are honoured.

## Chronological Splits (Task 6.2)

`macrosignal.backtest.splits.walk_forward_splits(start, end, resolver, ...)`
(or `split_plan_from_config(WalkForwardSplitSpec, ...)`) builds a `SplitPlan`
of `ChronoSplit` folds with explicit `train`, optional `validation` and `test`
date ranges snapped to trading sessions. Folds are ordered and never overlap
(`train < validation < test`, consecutive test windows contiguous and
disjoint); `expanding` windows start at the sample start, `rolling` windows
keep `rolling_train_years`. Boundaries are anchored on the declared sample
start so month arithmetic never drifts. The first training window must hold at
least `minimum_train_years` and `min_train_sessions` sessions (`SplitError`
otherwise). `SplitPlan.to_record()` gives the JSON definition plus its
`plan_hash` for the run manifest. Random splits are not offered.

## Expanding Walk-Forward Engine (Task 6.3)

`macrosignal.backtest.walk_forward.WalkForwardEngine(plan, resolver, fit,
predict)` walks an expanding `SplitPlan`: per fold it fits on the training
window and predicts each validation session, then refits on training +
validation (`fit_cutoff`) and predicts each test session. Refits happen only at
these fold boundaries, at the close of the last session of the fit window.
Inputs are `TimedRow(available_at, payload)`; the callables receive a
`HistoryView` that contains only rows available inside the allowed bounds
(fit: window start .. cutoff; predict: up to the decision time, by default the
session close) and raises `FutureAccessError` if asked for later data.
`FitRecord` stores the fit id, fold, segment, window bounds, cutoff and row
count; `PredictionRecord` stores the fit id and cutoff each prediction used;
`WalkForwardResult.result_hash` makes runs comparable.

## Rolling Walk-Forward Engine (Task 6.4)

`RollingWalkForwardEngine` runs `rolling` split plans with the same contract
as the expanding engine, but every fit uses a fixed-length window that ends at
its cutoff: the fold's training window for the validation fit, and the same
length shifted to end at `fit_cutoff` for the test refit (start snapped to the
next session). Rows older than the window start are dropped deterministically
and counted in `FitRecord.n_rows_dropped_before_window`; rows after the cutoff
are never visible; input order does not matter. `refit_schedule()` lists every
`(fit_id, window start, window end, cutoff)` before fitting, and each engine
refuses a plan of the other window type.

## Availability Gate Implementation (Task 6.5)

`macrosignal.backtest.gate.AvailabilityGate.check(decision_time, inputs)`
enforces `max(available_at) <= decision_time` over every `GateInput` a
decision uses. Adapters convert macro observations
(`inputs_from_observations`), as-of feature cells (`inputs_from_cells`),
expectations (`inputs_from_expectations`) and regime states
(`inputs_from_regimes`, which uses `max(as_of, fit_cutoff)` and always blocks
diagnostic / smoothed states). Any violation raises `AvailabilityGateError`
naming every offending source, feature, `available_at` and the decision time;
the run stops. Passed checks append a `GateRecord` (inputs counted, latest
availability and the input that set it) for the audit trail. The gate has no
disable switch; the simulator (Task 6.10) calls it for every decision.

## Event-to-Trade Timeline (Task 6.6)

`macrosignal.backtest.timeline.resolve_timeline(information_time, preset,
resolver, signal_delay, decision_delay, min_lead)` returns a
`ResolvedTimeline`: the `DecisionTimeline` (information, signal, decision,
execution and mark times) plus signal session, execution session and fill
field. Presets resolve through the trading calendar: `next_session_close`
fills at the close of the session after the signal session (the first session
closing after the decision); `next_session_open` at the first open strictly
after the decision; `same_day_close` at the first close at least `min_lead`
(15 minutes by default) after the decision, else the next close. The mark time
is the execution session's close. `scheduled_timeline(signal_session, preset)`
covers routine decisions (at the signal session close, or `min_lead` before it
for `same_day_close`). `check_fill(...)` rejects explicitly requested fills at
or before the decision, same-day closes without the lead, and
`next_session_close` fills on the signal bar itself.

## Execution-Price & Return-Contract Validator (Task 6.7)

`macrosignal.backtest.contract.validate_execution_inputs(contract, metadata,
execution_prices, research_returns, resolver)` runs before a simulation and
collects every mismatch into one `ContractValidationError`: asset return
conventions and research return series that differ from the contract's
research spec; providers whose declared adjustment cannot supply
dividend-inclusive research returns; execution prices whose field /
adjustment differ from the contract (including mixed adjusted / unadjusted
values for one asset), whose provider or currency differ from the asset
metadata, that are not stamped exactly at the session open (open fills) or
close (close fills, early closes included), or that are duplicated.
`contract_record(contract)` is the hashed JSON record of the chosen contract
stored in the backtest manifest.

## Transaction Costs & Slippage (Task 6.8)

`macrosignal.backtest.costs.CostScenario` charges basis points of absolute
traded notional (weight change as a fraction of portfolio value) per asset:
`commission_bps + half_spread_bps + slippage_bps`, with optional per-asset
overrides; cash movements are free. `CostModel` requires `base` and
`stressed` scenarios (stressed never cheaper) and
`CostModel.from_config(CostSpec)` maps `costs.base_bps` / `costs.stressed_bps`.
`gross_and_net(gross, traded, model)` returns, per session, the gross return,
traded notional, each scenario's cost and a separate net return per scenario
(`net = gross - cost`, costs of trades at the close of `d` charged to `d`), so
gross results are never overwritten by net ones.

## Turnover & Rebalance Accounting (Task 6.9)

`macrosignal.backtest.accounting.drift(weights, asset_returns, cash_return)`
returns the session's portfolio return and the drifted weights (a held asset
without a return is an `AccountingError`). `rebalance(pre_trade, target,
universe, execution_time)` produces a `RebalanceRecord`: pre- and post-trade
weights (with `CASH`), per-asset traded notional `|post - pre|`, total
notional traded, one-way turnover `0.5 * sum |post - pre|` over risky assets
(the validator's definition), the rebalance session and execution timestamp,
and explicit universe changes: `entries`, `exits` and `forced_exits` (held
assets not tradable on the execution session, with the reason). Targets on
non-tradable assets are refused. `RebalanceRecord.traded()` is exactly what
the cost model charges.

## Execution Simulator with Cash (Task 6.10)

`macrosignal.backtest.simulator.Simulator(contract, resolver, returns, cash,
universe, costs, constraints, schedule).run(strategy, start, end)` is the
daily close-to-close simulator. Each session: holdings from the previous close
earn research returns and uninvested capital earns the contract's cash
return (a missing cash return stops the run, it never defaults to zero);
on each scheduled signal session the timeline is resolved with
`scheduled_timeline`, the strategy receives a `DecisionContext` (decision
time, execution session, tradable universe on that session, current weights,
returns of sessions closed by the decision) and returns target weights with
the stamped inputs it used; the availability gate and the unified weight
validator run on every decision; at the execution session's close the drifted
holdings are rebalanced (assets without a price that session cannot be
traded) and positions in assets leaving the tradable universe are liquidated
to cash at their last tradable close. Traded notional (scaled to start-of-day
value) feeds the cost model, giving gross and per-scenario net returns and
NAVs. The first session has no holding period (start all cash). Cash series,
research specs and the contract must agree; `next_session_open` is refused
because it needs open-to-close returns.

## Benchmark & Ablation Suite (Task 6.11)

`macrosignal.backtest.ablation.standard_suite(provider, weights, static,
cash)` builds the comparison set: benchmarks `equal_weight`, `static` and
`vol_target` (static allocation scaled to an ex-ante volatility target using
covariance from returns visible at the decision), the combined
`signal_full` long / flat strategy, and ablations `no_regime`, `no_surprise`,
`no_trend`, `regime_only` and `surprise_only` (component weights set to zero).
Component scores come from a `ComponentProvider(ctx)` that also returns the
stamped inputs for the gate. `run_suite(simulator, members, start, end)` runs
every member through one `Simulator`, so chronology, preset, universe, cash,
constraints and cost scenarios are identical (a chronology mismatch raises),
and returns standardized `SuiteRow` summaries (sessions, rebalances, mean
turnover, gross / net final NAV, total cost per scenario) and a long-format
daily return table (`session, strategy, gross, net_<scenario>`).

## Backtest Run Manifest & Artifact Writer (Task 6.12)

`macrosignal.backtest.manifest.write_backtest(registry, run, suite, contract=,
costs=, search_registry=, created_at=, split_plan=, fits=)` writes one
`backtest` artifact whose id is the `ResearchRun.run_id`. `manifest.json`
records the full run (snapshot id, protocol id / version, embedded configs and
hashes, seed, code commit), the search registry record (which must match the
run's `search_registry_id`), the split plan with its hash, model fit ids and
cutoffs, the hashed execution contract, the cost scenarios, per-strategy
decision / rebalance / gate counts and the hash and row count of every result
table. Tables (`summary.json`, `daily_returns.csv`, `decisions.json`,
`rebalances.json`) carry `run_id` on every row, so each figure or table traces
to one run. The artifact registry refuses to overwrite a completed run with
different content (`ImmutableArtifactError`); identical re-writes are no-ops.

## Deterministic Backtest Regression Fixture (Task 6.13)

`macrosignal.backtest.regression.run_regression_scenario()` runs a frozen,
fully synthetic end-to-end backtest (`macrosignal.backtest.synthetic`: seeded
price paths for SPY/TLT/GLD-like assets, GLD listing mid-sample; 2022-2023,
weekly rebalance, `next_session_close`, base / stressed costs, the full
benchmark + signal + ablation suite). `fingerprint()` reduces it to final
NAVs (gross and net), costs, turnover and rebalance counts rounded to 10
decimals plus a hash of the rounded daily return table. The expected values
live in `tests/regression/fixtures/backtest_regression.json` under
`BACKTEST_FIXTURE_VERSION`; `tests/regression/test_backtest_regression.py`
fails on any drift. To record an intended change, bump the version and run
`python -m macrosignal.backtest.regression --write
tests/regression/fixtures/backtest_regression.json`; the writer refuses to
change the fingerprint of an existing version, and old versions stay in the
file as history.
