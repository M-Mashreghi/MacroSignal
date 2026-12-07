"""Performance metrics with an explicit risk-free policy.

All metrics use simple per-session returns over **holding periods** (the first
simulated session has no holding period and is excluded).  Annualization uses
``periods_per_year`` (252 by default).

* ``total_return``, ``cagr`` (geometric), ``ann_vol`` (sample std x sqrt(P));
* ``sharpe`` = mean excess return / std of excess return x sqrt(P), where
  excess = return - risk-free return of the same session;
* ``sortino`` = mean excess / downside deviation of excess (target 0) x sqrt(P);
* ``max_drawdown`` (negative number) and ``calmar`` = CAGR / |max drawdown|;
* ``hit_rate`` = share of sessions with a positive return.

The risk-free series must come from the run's declared
:class:`~macrosignal.domain.RiskFreeSpec` (``zero`` or a documented proxy);
:func:`strategy_metrics` refuses a series of another mode / id and any session
without a risk-free value - it never assumes zero silently.  Gross and every
net cost scenario are reported separately, together with turnover and
exposure metrics from the simulation's rebalances and daily weights.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import date

import numpy as np
from pydantic import BaseModel, ConfigDict

from macrosignal.backtest.accounting import CASH
from macrosignal.backtest.simulator import SimulationResult
from macrosignal.domain import RiskFreeSpec
from macrosignal.portfolio.cash import CashReturnSeries

PERIODS_PER_YEAR = 252


class MetricsError(ValueError):
    """Inputs are insufficient or inconsistent for metric computation."""


class PerformanceMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    start: date
    end: date
    n_periods: int
    total_return: float
    cagr: float
    ann_vol: float
    sharpe: float | None
    sortino: float | None
    max_drawdown: float
    calmar: float | None
    hit_rate: float
    mean_excess_ann: float


def drawdown_series(returns: list[float]) -> list[float]:
    nav, peak, out = 1.0, 1.0, []
    for r in returns:
        nav *= 1.0 + r
        peak = max(peak, nav)
        out.append(nav / peak - 1.0)
    return out


def compute_metrics(
    returns: Mapping[date, float],
    risk_free: Mapping[date, float],
    periods_per_year: int = PERIODS_PER_YEAR,
) -> PerformanceMetrics:
    days = sorted(returns)
    if len(days) < 2:
        raise MetricsError("need at least two return periods")
    missing = [d for d in days if d not in risk_free]
    if missing:
        raise MetricsError(f"no risk-free return for {missing[:3]} (never assumed zero)")
    r = np.array([returns[d] for d in days], dtype=float)
    rf = np.array([risk_free[d] for d in days], dtype=float)
    if not np.all(np.isfinite(r)) or not np.all(np.isfinite(rf)):
        raise MetricsError("returns must be finite")
    ex = r - rf
    n = len(r)
    total = float(np.prod(1.0 + r) - 1.0)
    years = n / periods_per_year
    cagr = float((1.0 + total) ** (1.0 / years) - 1.0) if total > -1 else -1.0
    sd = float(np.std(r, ddof=1))
    sd_ex = float(np.std(ex, ddof=1))
    down = ex[ex < 0]
    dd_dev = float(np.sqrt(np.sum(down**2) / n)) if n else 0.0
    root = math.sqrt(periods_per_year)
    sharpe = float(np.mean(ex) / sd_ex * root) if sd_ex > 0 else None
    sortino = float(np.mean(ex) / dd_dev * root) if dd_dev > 0 else None
    mdd = float(min(drawdown_series(list(r)) + [0.0]))
    return PerformanceMetrics(
        start=days[0],
        end=days[-1],
        n_periods=n,
        total_return=total,
        cagr=cagr,
        ann_vol=sd * root,
        sharpe=sharpe,
        sortino=sortino,
        max_drawdown=mdd,
        calmar=cagr / abs(mdd) if mdd < 0 else None,
        hit_rate=float(np.mean(r > 0)),
        mean_excess_ann=float(np.mean(ex) * periods_per_year),
    )


class TradingMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    n_rebalances: int
    mean_turnover_per_rebalance: float
    annual_turnover: float
    mean_gross_exposure: float
    mean_net_exposure: float
    mean_cash_weight: float
    max_gross_exposure: float


class StrategyMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    risk_free: RiskFreeSpec
    periods_per_year: int
    gross: PerformanceMetrics
    net: dict[str, PerformanceMetrics]
    trading: TradingMetrics


def holding_returns(result: SimulationResult) -> list[date]:
    """Sessions with a holding period (all but the first simulated session)."""
    return [p.session for p in result.returns[1:]]


def trading_metrics(
    result: SimulationResult, periods_per_year: int = PERIODS_PER_YEAR
) -> TradingMetrics:
    days = holding_returns(result)
    daily = {d.session: d for d in result.daily}
    gross = [sum(abs(w) for a, w in daily[d].start_weights.items() if a != CASH) for d in days]
    net = [sum(w for a, w in daily[d].start_weights.items() if a != CASH) for d in days]
    cash = [daily[d].start_weights.get(CASH, 0.0) for d in days]
    turns = [r.turnover for r in result.rebalances]
    years = len(days) / periods_per_year
    return TradingMetrics(
        n_rebalances=len(turns),
        mean_turnover_per_rebalance=float(np.mean(turns)) if turns else 0.0,
        annual_turnover=float(sum(turns) / years) if years else 0.0,
        mean_gross_exposure=float(np.mean(gross)),
        mean_net_exposure=float(np.mean(net)),
        mean_cash_weight=float(np.mean(cash)),
        max_gross_exposure=float(max(gross)),
    )


def strategy_metrics(
    result: SimulationResult,
    risk_free: CashReturnSeries,
    spec: RiskFreeSpec,
    periods_per_year: int = PERIODS_PER_YEAR,
) -> StrategyMetrics:
    if risk_free.mode != ("zero" if spec.mode.value == "zero" else "proxy"):
        raise MetricsError(f"risk-free series mode {risk_free.mode!r} does not match {spec.mode}")
    if risk_free.proxy_series_id != spec.series_id:
        raise MetricsError(
            f"risk-free series {risk_free.proxy_series_id!r} is not the declared {spec.series_id!r}"
        )
    rf = {d: v for d, v in risk_free.as_dict().items() if v is not None}
    days = holding_returns(result)
    gross = result.gross()
    scenarios = sorted(result.returns[0].net_returns) if result.returns else []
    return StrategyMetrics(
        risk_free=spec,
        periods_per_year=periods_per_year,
        gross=compute_metrics({d: gross[d] for d in days}, rf, periods_per_year),
        net={
            s: compute_metrics({d: result.net(s)[d] for d in days}, rf, periods_per_year)
            for s in scenarios
        },
        trading=trading_metrics(result, periods_per_year),
    )
