"""Optional constrained mean-variance research baseline (ex-ante inputs only).

Solves ``max_w  mu'w - (risk_aversion / 2) w'Sw`` with SLSQP subject to

* ``min_weight <= w_a <= max_weight`` (long-only unless ``allow_short``),
* ``sum w_a <= max_gross`` (the remainder is cash; never levered by default),
* ``0.5 * sum |w_a - w_prev_a| <= max_turnover`` when declared,

where ``mu`` are :class:`ExpectedReturns` (for example combined scores mapped
to annualized return views) and ``S`` the ex-ante covariance estimate.  Both
must be stamped at or before the rebalance: an estimate fitted on a later
session or expected returns created after ``decision_time`` are refused.

Only assets that are tradable, have a risk estimate and an expected return are
optimized; the others are excluded with a reason.

Deterministic fallback: if the problem is infeasible or the optimizer fails,
or the solution does not pass :func:`validate_weights`, the method returns the
previous weights restricted to the tradable universe when they are valid, and
otherwise all cash - flagged in the report, never silently.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime

import numpy as np
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from scipy.optimize import minimize  # type: ignore[import-untyped]

from macrosignal.domain import CashReturnSpec
from macrosignal.portfolio.allocation import TargetWeights
from macrosignal.portfolio.risk import CovarianceEstimate
from macrosignal.portfolio.universe import TradableUniverse
from macrosignal.portfolio.validator import (
    WeightConstraints,
    WeightValidationReport,
    validate_weights,
)


class ExpectedReturns(BaseModel):
    """Annualized expected-return views and when they became known."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    created_at: AwareDatetime
    source: str
    values: dict[str, float]


class MeanVarianceSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    risk_aversion: float = Field(default=5.0, gt=0)
    constraints: WeightConstraints = WeightConstraints(max_weight=0.6)
    max_iter: int = Field(default=500, ge=1)


class MeanVarianceReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    assets: tuple[str, ...]
    excluded: dict[str, str]
    converged: bool
    fallback: str | None
    message: str
    objective: float | None
    ex_ante_return: float
    ex_ante_vol: float
    validation: WeightValidationReport


class InputChronologyError(ValueError):
    """An optimizer input was not available at the decision time."""


def _target(
    universe: TradableUniverse, weights: Mapping[str, float], cash: CashReturnSpec, notes: tuple
) -> TargetWeights:
    w = {a: float(x) for a, x in weights.items() if abs(x) > 1e-12}
    return TargetWeights(
        session=universe.date,
        method="mean_variance",
        weights=w,
        cash_weight=1.0 - sum(w.values()),
        cash_policy=cash,
        notes=notes,
    )


def mean_variance(
    universe: TradableUniverse,
    estimate: CovarianceEstimate,
    expected: ExpectedReturns,
    decision_time: datetime,
    cash_policy: CashReturnSpec,
    settings: MeanVarianceSettings | None = None,
    previous: Mapping[str, float] | None = None,
) -> tuple[TargetWeights, MeanVarianceReport]:
    s = settings or MeanVarianceSettings()
    c = s.constraints
    if decision_time.tzinfo is None or decision_time.utcoffset() is None:
        raise InputChronologyError("decision_time must be timezone-aware")
    if estimate.rebalance_session > universe.date or estimate.fit_time > decision_time:
        raise InputChronologyError("risk estimate is from after the decision")
    if expected.created_at > decision_time:
        raise InputChronologyError(
            f"expected returns created {expected.created_at} after decision {decision_time}"
        )
    excluded: dict[str, str] = {}
    for a in sorted(set(estimate.assets) | set(expected.values) | set(universe.assets)):
        if a not in universe.assets:
            excluded[a] = f"not tradable ({universe.excluded.get(a, 'not configured')})"
        elif a not in estimate.assets:
            excluded[a] = "no risk estimate"
        elif a not in expected.values or not np.isfinite(expected.values[a]):
            excluded[a] = "no expected return"
    assets = [a for a in estimate.assets if a not in excluded]
    prev = {a: w for a, w in (previous or {}).items() if a != "CASH"}

    def finish(
        weights: Mapping[str, float],
        converged: bool,
        fallback: str | None,
        msg: str,
        obj: float | None,
    ) -> tuple[TargetWeights, MeanVarianceReport]:
        notes = (f"fallback: {fallback}",) if fallback else ()
        tw = _target(universe, weights, cash_policy, notes)
        idx = [estimate.assets.index(a) for a in tw.weights]
        wv = np.array(list(tw.weights.values()))
        cov = estimate.matrix[np.ix_(idx, idx)] if idx else np.zeros((0, 0))
        mu = np.array([expected.values.get(a, 0.0) for a in tw.weights])
        return tw, MeanVarianceReport(
            assets=tuple(assets),
            excluded=excluded,
            converged=converged,
            fallback=fallback,
            message=msg,
            objective=obj,
            ex_ante_return=float(mu @ wv) if idx else 0.0,
            ex_ante_vol=float(np.sqrt(max(wv @ cov @ wv, 0.0))) if idx else 0.0,
            validation=validate_weights(tw, universe, c, prev if previous is not None else None),
        )

    def fallback(msg: str) -> tuple[TargetWeights, MeanVarianceReport]:
        if previous is not None:
            kept = {a: w for a, w in prev.items() if a in universe.assets}
            cand = _target(universe, kept, cash_policy, ())
            if validate_weights(cand, universe, c).ok:
                return finish(kept, False, "previous_weights", msg, None)
        return finish({}, False, "cash", msg, None)

    if not assets:
        return finish({}, True, None, "no optimizable assets; fully in cash", None)
    idx = [estimate.assets.index(a) for a in assets]
    cov = estimate.matrix[np.ix_(idx, idx)]
    cov = (cov + cov.T) / 2
    mu = np.array([expected.values[a] for a in assets])
    n = len(assets)
    lam = s.risk_aversion
    lo = c.min_weight if c.allow_short else max(c.min_weight, 0.0)
    bounds = [(lo, c.max_weight)] * n
    w_prev = np.array([prev.get(a, 0.0) for a in assets])
    outside_turnover = 0.5 * sum(abs(w) for a, w in prev.items() if a not in assets)

    def objective(w: np.ndarray) -> tuple[float, np.ndarray]:
        sw = cov @ w
        return float(-(mu @ w) + 0.5 * lam * (w @ sw)), -mu + lam * sw

    cons: list[dict] = [
        {"type": "ineq", "fun": lambda w: c.max_gross - np.sum(np.abs(w))},
        {"type": "ineq", "fun": lambda w: (1.0 - c.min_cash) - np.sum(w)},
    ]
    if c.max_turnover is not None and previous is not None:
        budget = c.max_turnover - outside_turnover
        if budget < -1e-12:
            return fallback("turnover budget exhausted by non-optimizable holdings")
        cons.append({"type": "ineq", "fun": lambda w: budget - 0.5 * np.sum(np.abs(w - w_prev))})
    x0 = np.clip(w_prev if previous is not None else np.zeros(n), lo, c.max_weight)
    res = minimize(
        objective,
        x0,
        jac=True,
        method="SLSQP",
        bounds=bounds,
        constraints=cons,
        options={"maxiter": s.max_iter, "ftol": 1e-12},
    )
    if not res.success or not np.all(np.isfinite(res.x)):
        return fallback(f"optimizer failed: {res.message}")
    w = np.where(np.abs(res.x) < 1e-10, 0.0, res.x)
    weights = {a: float(x) for a, x in zip(assets, w, strict=True)}
    tw, rep = finish(weights, True, None, str(res.message), float(res.fun))
    if not rep.validation.ok:
        return fallback("solution violated constraints")
    return tw, rep
