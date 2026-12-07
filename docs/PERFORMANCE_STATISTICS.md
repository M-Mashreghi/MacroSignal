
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
