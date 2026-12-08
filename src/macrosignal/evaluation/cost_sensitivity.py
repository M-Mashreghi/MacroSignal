"""Transaction-cost sensitivity without re-tuning.

Portfolio weights do not depend on costs in the simulator (costs are charged
on the traded notional of a fixed weight path), so one simulation can be
re-priced under any **uniform** cost level ``c`` (bps of traded notional)
exactly: ``net_d(c) = gross_d - traded_d * c / 1e4``.  The strategy is never
re-run or re-tuned per cost level.

:func:`cost_sensitivity` reports, for zero, the run's declared scenarios and a
bps grid: annualized net return, net Sharpe (over the declared risk-free
series), cumulative return and the degradation versus gross, next to annual
turnover.  ``breakeven_bps`` is the uniform cost at which the mean net excess
return reaches zero (or, with ``benchmark``, the benchmark's mean net return
at its own declared base scenario); it is linear in ``c`` and solved exactly.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import date

import numpy as np
from pydantic import BaseModel, ConfigDict

from macrosignal.backtest.simulator import SimulationResult
from macrosignal.evaluation.metrics import MetricsError, holding_returns


class CostPoint(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    label: str
    bps: float | None
    ann_return: float
    sharpe: float | None
    total_return: float
    degradation_ann: float


class CostSensitivity(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    annual_turnover: float
    mean_daily_traded: float
    points: tuple[CostPoint, ...]
    breakeven_bps_vs_zero: float | None
    breakeven_bps_vs_benchmark: float | None
    note: str


def cost_sensitivity(
    result: SimulationResult,
    risk_free: Mapping[date, float],
    *,
    grid_bps: Sequence[float] = (0, 2, 5, 10, 15, 25, 50),
    benchmark: SimulationResult | None = None,
    benchmark_scenario: str = "base",
    periods_per_year: int = 252,
) -> CostSensitivity:
    days = holding_returns(result)
    if any(d not in risk_free for d in days):
        raise MetricsError("risk-free return missing for some sessions")
    pts = {p.session: p for p in result.returns}
    g = np.array([pts[d].gross_return for d in days])
    t = np.array([pts[d].traded_notional for d in days])
    rf = np.array([risk_free[d] for d in days])
    root = math.sqrt(periods_per_year)

    def point(label: str, net: np.ndarray, bps: float | None) -> CostPoint:
        ex = net - rf
        sd = ex.std(ddof=1)
        return CostPoint(
            label=label,
            bps=bps,
            ann_return=float(net.mean() * periods_per_year),
            sharpe=float(ex.mean() / sd * root) if sd > 0 else None,
            total_return=float(np.prod(1 + net) - 1),
            degradation_ann=float((g.mean() - net.mean()) * periods_per_year),
        )

    out = [point("gross", g, 0.0)]
    for name in sorted(result.returns[-1].net_returns):
        out.append(point(name, np.array([pts[d].net_returns[name] for d in days]), None))
    out += [point(f"{c:g}bps", g - t * c / 1e4, float(c)) for c in grid_bps]
    mt = float(t.mean())
    be0 = float((g - rf).mean() / mt * 1e4) if mt > 0 else None
    be_b = None
    if benchmark is not None:
        bp = {p.session: p for p in benchmark.returns}
        if any(d not in bp for d in days):
            raise MetricsError("benchmark does not cover the strategy's sessions")
        target = float(np.mean([bp[d].net_returns[benchmark_scenario] for d in days]))
        be_b = float((g.mean() - target) / mt * 1e4) if mt > 0 else None
    years = len(days) / periods_per_year
    return CostSensitivity(
        annual_turnover=float(sum(r.turnover for r in result.rebalances) / years),
        mean_daily_traded=mt,
        points=tuple(out),
        breakeven_bps_vs_zero=be0,
        breakeven_bps_vs_benchmark=be_b,
        note=(
            "Re-priced from one fixed weight path with uniform per-unit costs; the strategy "
            "was not re-run or re-tuned for any cost level. Breakeven is the uniform cost "
            "(bps of traded notional) equating mean net (excess) returns."
        ),
    )
