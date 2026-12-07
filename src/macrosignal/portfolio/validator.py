"""Unified target-weight validator for every portfolio method.

:func:`validate_weights` checks one :class:`TargetWeights` against declared
:class:`WeightConstraints` and the as-of :class:`TradableUniverse`:

* every weight (and cash) is finite;
* asset weights plus cash sum to 1;
* per-asset bounds ``min_weight <= w_a <= max_weight``;
* shorting policy (``allow_short=False`` rejects any negative asset weight);
* leverage: gross exposure ``sum |w_a| <= max_gross``;
* cash bounds (``min_cash <= cash``; negative cash only when ``allow_borrowing``);
* turnover against the previous weights ``0.5 * sum |w_a - w_prev_a|`` (cash
  excluded, missing assets count as 0) ``<= max_turnover`` when declared;
* tradability: no non-zero weight on an asset that is not tradable on the
  session.

The validator never repairs weights: it returns every violation so the caller
(backtest, report) can block the run.  :func:`require_valid` raises
:class:`WeightValidationError` listing all violations.
"""

from __future__ import annotations

import math
from collections.abc import Mapping

from pydantic import BaseModel, ConfigDict, Field, model_validator

from macrosignal.portfolio.allocation import TargetWeights
from macrosignal.portfolio.universe import TradableUniverse

TOLERANCE = 1e-6


class WeightConstraints(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    min_weight: float = 0.0
    max_weight: float = Field(default=1.0, gt=0)
    max_gross: float = Field(default=1.0, gt=0)
    allow_short: bool = False
    min_cash: float = 0.0
    allow_borrowing: bool = False
    max_turnover: float | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def _check(self) -> WeightConstraints:
        if self.min_weight > self.max_weight:
            raise ValueError("min_weight must be <= max_weight")
        if self.min_weight < 0 and not self.allow_short:
            raise ValueError("negative min_weight requires allow_short=True")
        if self.min_cash < 0 and not self.allow_borrowing:
            raise ValueError("negative min_cash requires allow_borrowing=True")
        return self


class WeightViolation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    check: str
    asset: str | None
    detail: str


class WeightValidationReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    method: str
    session: str
    ok: bool
    gross_exposure: float
    turnover: float | None
    violations: tuple[WeightViolation, ...]


class WeightValidationError(ValueError):
    """Target weights violate the declared portfolio constraints."""


def turnover(weights: Mapping[str, float], previous: Mapping[str, float]) -> float:
    """One-way turnover ``0.5 * sum |w - w_prev|`` over risky assets (cash excluded)."""
    names = set(weights) | set(previous)
    return 0.5 * sum(abs(weights.get(a, 0.0) - previous.get(a, 0.0)) for a in names)


def validate_weights(
    target: TargetWeights,
    universe: TradableUniverse,
    constraints: WeightConstraints,
    previous: Mapping[str, float] | None = None,
) -> WeightValidationReport:
    c = constraints
    v: list[WeightViolation] = []

    def add(check: str, asset: str | None, detail: str) -> None:
        v.append(WeightViolation(check=check, asset=asset, detail=detail))

    if universe.date != target.session:
        add("session", None, f"universe is for {universe.date}, weights for {target.session}")
    values = {**target.weights, "CASH": target.cash_weight}
    for a, w in sorted(values.items()):
        if not math.isfinite(w):
            add("finite", a, f"weight {w!r} is not finite")
    finite = all(math.isfinite(w) for w in values.values())
    if finite and abs(sum(values.values()) - 1.0) > TOLERANCE:
        add("sum", None, f"asset weights plus cash sum to {sum(values.values()):.8f}, not 1")
    for a, w in sorted(target.weights.items()):
        if not math.isfinite(w):
            continue
        if w < 0 and not c.allow_short:
            add("short", a, f"short weight {w:.6f} not allowed")
        if w > c.max_weight + TOLERANCE:
            add("upper_bound", a, f"weight {w:.6f} > max_weight {c.max_weight}")
        if w != 0 and w < c.min_weight - TOLERANCE:
            add("lower_bound", a, f"weight {w:.6f} < min_weight {c.min_weight}")
        if w != 0 and a not in universe.assets:
            reason = universe.excluded.get(a)
            add("tradability", a, f"not tradable on {universe.date} ({reason or 'unknown'})")
    gross = sum(abs(w) for w in target.weights.values() if math.isfinite(w))
    if gross > c.max_gross + TOLERANCE:
        add("leverage", None, f"gross exposure {gross:.6f} > max_gross {c.max_gross}")
    if math.isfinite(target.cash_weight):
        if target.cash_weight < 0 and not c.allow_borrowing:
            add("cash", "CASH", f"negative cash {target.cash_weight:.6f} (borrowing not allowed)")
        elif target.cash_weight < c.min_cash - TOLERANCE:
            add("cash", "CASH", f"cash {target.cash_weight:.6f} < min_cash {c.min_cash}")
    to: float | None = None
    if previous is not None and finite:
        to = turnover(target.weights, {a: w for a, w in previous.items() if a != "CASH"})
        if c.max_turnover is not None and to > c.max_turnover + TOLERANCE:
            add("turnover", None, f"turnover {to:.6f} > max_turnover {c.max_turnover}")
    return WeightValidationReport(
        method=target.method,
        session=target.session.isoformat(),
        ok=not v,
        gross_exposure=gross,
        turnover=to,
        violations=tuple(v),
    )


def require_valid(
    target: TargetWeights,
    universe: TradableUniverse,
    constraints: WeightConstraints,
    previous: Mapping[str, float] | None = None,
) -> WeightValidationReport:
    report = validate_weights(target, universe, constraints, previous)
    if not report.ok:
        lines = "; ".join(f"[{x.check}] {x.asset or '-'}: {x.detail}" for x in report.violations)
        raise WeightValidationError(f"{target.method} on {target.session}: {lines}")
    return report
