"""Drawdown, tail-risk, exposure and concentration analytics.

Computed from the same holding-period return series as the metrics suite
(:func:`macrosignal.evaluation.metrics.holding_returns`), so numbers in the
dashboard, report and metric tables are always consistent.

* :func:`drawdown_episodes` - every peak-to-trough-to-recovery episode with
  start (peak), trough, recovery (or ``None`` if unrecovered), depth and
  durations in sessions;
* :func:`tail_risk` - historical VaR / expected shortfall at declared levels
  (losses as positive numbers), worst session, skewness, excess kurtosis;
* :func:`exposure_series` - per-session gross / net exposure, cash weight,
  number of positions, largest weight and Herfindahl concentration
  (``sum w_i^2 / (sum |w_i|)^2`` on risky weights; 1 = single asset).

:func:`risk_report` bundles all of it for one return scenario into a
JSON-serializable :class:`RiskReport` for dashboards and reports.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date

import numpy as np
from pydantic import BaseModel, ConfigDict

from macrosignal.backtest.accounting import CASH
from macrosignal.backtest.simulator import SimulationResult
from macrosignal.evaluation.metrics import MetricsError, holding_returns


class DrawdownEpisode(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    peak: date
    trough: date
    recovery: date | None
    depth: float
    sessions_to_trough: int
    sessions_to_recovery: int | None
    duration_sessions: int


def drawdown_episodes(returns: Mapping[date, float]) -> list[DrawdownEpisode]:
    days = sorted(returns)
    if not days:
        return []
    nav, peak_nav = 1.0, 1.0
    peak_i = -1  # index of peak; -1 = before first session (starting value)
    out: list[DrawdownEpisode] = []
    trough_i, trough_dd = None, 0.0
    for i, d in enumerate(days):
        nav *= 1.0 + returns[d]
        if nav >= peak_nav:
            if trough_i is not None:
                out.append(_episode(days, peak_i, trough_i, i, trough_dd))
            peak_nav, peak_i, trough_i, trough_dd = nav, i, None, 0.0
        else:
            dd = nav / peak_nav - 1.0
            if dd < trough_dd:
                trough_i, trough_dd = i, dd
    if trough_i is not None:
        out.append(_episode(days, peak_i, trough_i, None, trough_dd))
    return out


def _episode(
    days: Sequence[date], peak_i: int, trough_i: int, rec_i: int | None, depth: float
) -> DrawdownEpisode:
    p = max(peak_i, 0)
    end = rec_i if rec_i is not None else len(days) - 1
    return DrawdownEpisode(
        peak=days[p],
        trough=days[trough_i],
        recovery=days[rec_i] if rec_i is not None else None,
        depth=depth,
        sessions_to_trough=trough_i - peak_i,
        sessions_to_recovery=(rec_i - trough_i) if rec_i is not None else None,
        duration_sessions=end - peak_i,
    )


class TailRisk(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    n_periods: int
    var: dict[str, float]
    expected_shortfall: dict[str, float]
    worst_return: float
    worst_session: date
    skewness: float
    excess_kurtosis: float


def tail_risk(returns: Mapping[date, float], levels: Sequence[float] = (0.95, 0.99)) -> TailRisk:
    days = sorted(returns)
    if len(days) < 20:
        raise MetricsError("tail statistics need at least 20 periods")
    r = np.array([returns[d] for d in days])
    var: dict[str, float] = {}
    es: dict[str, float] = {}
    for lv in levels:
        if not 0.5 < lv < 1:
            raise MetricsError("levels must be in (0.5, 1)")
        q = float(np.quantile(r, 1 - lv))
        var[f"{lv:.2f}"] = -q
        es[f"{lv:.2f}"] = -float(r[r <= q].mean())
    z = (r - r.mean()) / r.std(ddof=0) if r.std(ddof=0) > 0 else np.zeros_like(r)
    w = int(np.argmin(r))
    return TailRisk(
        n_periods=len(r),
        var=var,
        expected_shortfall=es,
        worst_return=float(r[w]),
        worst_session=days[w],
        skewness=float(np.mean(z**3)),
        excess_kurtosis=float(np.mean(z**4) - 3.0),
    )


class ExposurePoint(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    session: date
    gross: float
    net: float
    cash: float
    n_positions: int
    max_weight: float
    herfindahl: float


def exposure_series(result: SimulationResult) -> list[ExposurePoint]:
    """Exposure of the holdings carried into each holding-period session."""
    daily = {d.session: d for d in result.daily}
    out: list[ExposurePoint] = []
    for d in holding_returns(result):
        w = {a: v for a, v in daily[d].start_weights.items() if a != CASH and abs(v) > 1e-12}
        gross = sum(abs(v) for v in w.values())
        out.append(
            ExposurePoint(
                session=d,
                gross=gross,
                net=sum(w.values()),
                cash=daily[d].start_weights.get(CASH, 0.0),
                n_positions=len(w),
                max_weight=max((abs(v) for v in w.values()), default=0.0),
                herfindahl=sum(v * v for v in w.values()) / gross**2 if gross > 0 else 0.0,
            )
        )
    return out


class RiskReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    scenario: str
    max_drawdown: float
    longest_drawdown_sessions: int
    n_drawdowns: int
    episodes: tuple[DrawdownEpisode, ...]
    tail: TailRisk
    mean_gross: float
    mean_net: float
    mean_cash: float
    mean_herfindahl: float
    max_weight: float
    exposure: tuple[ExposurePoint, ...]


def risk_report(result: SimulationResult, scenario: str = "gross") -> RiskReport:
    """Risk report for ``gross`` or a named net cost scenario."""
    days = holding_returns(result)
    series = result.gross() if scenario == "gross" else result.net(scenario)
    r = {d: series[d] for d in days}
    eps = drawdown_episodes(r)
    exp = exposure_series(result)
    return RiskReport(
        scenario=scenario,
        max_drawdown=min((e.depth for e in eps), default=0.0),
        longest_drawdown_sessions=max((e.duration_sessions for e in eps), default=0),
        n_drawdowns=len(eps),
        episodes=tuple(sorted(eps, key=lambda e: e.depth)),
        tail=tail_risk(r),
        mean_gross=float(np.mean([p.gross for p in exp])),
        mean_net=float(np.mean([p.net for p in exp])),
        mean_cash=float(np.mean([p.cash for p in exp])),
        mean_herfindahl=float(np.mean([p.herfindahl for p in exp])),
        max_weight=max(p.max_weight for p in exp),
        exposure=tuple(exp),
    )
