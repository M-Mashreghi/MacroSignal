"""Turnover and rebalance accounting.

Weights are fractions of portfolio value and always include ``CASH`` so they
sum to one.

* :func:`drift` - holdings after one session's returns: the portfolio return
  ``R = sum_a w_a r_a + w_cash r_cash`` and drifted weights
  ``w_a (1 + r_a) / (1 + R)``.  A held asset without a return for the session
  is an error (prices must exist for everything held).
* :func:`rebalance` - trade from drifted pre-trade weights to a validated
  target at an execution timestamp, producing a :class:`RebalanceRecord` with
  pre / post weights, per-asset traded notional ``|post - pre|``, total
  notional traded, one-way turnover ``0.5 * sum_a |post_a - pre_a|`` (risky
  assets; the same definition as the weight validator), and explicit
  universe changes: ``entries`` (new positions), ``exits`` (closed positions)
  and ``forced_exits`` (positions closed because the asset is not tradable on
  the execution session, with the reason).  A target weight on a
  non-tradable asset is refused.

:meth:`RebalanceRecord.traded` is the exact input of the cost model, so the
turnover reported and the notional charged can never diverge.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date

from pydantic import AwareDatetime, BaseModel, ConfigDict

from macrosignal.portfolio.allocation import TargetWeights
from macrosignal.portfolio.universe import TradableUniverse

CASH = "CASH"
_EPS = 1e-12


class AccountingError(ValueError):
    """Holdings, prices or targets are inconsistent."""


def drift(
    weights: Mapping[str, float], asset_returns: Mapping[str, float], cash_return: float
) -> tuple[float, dict[str, float]]:
    missing = sorted(
        a for a, w in weights.items() if a != CASH and w != 0 and a not in asset_returns
    )
    if missing:
        raise AccountingError(f"held assets without a return for the session: {missing}")
    growth = {
        a: w * (1.0 + (cash_return if a == CASH else asset_returns[a]))
        for a, w in weights.items()
        if w != 0 or a == CASH
    }
    total = sum(growth.values())
    if total <= 0:
        raise AccountingError("portfolio value is not positive")
    return total - 1.0, {a: v / total for a, v in growth.items()}


class RebalanceRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    session: date
    execution_time: AwareDatetime
    method: str
    pre_weights: dict[str, float]
    post_weights: dict[str, float]
    traded_by_asset: dict[str, float]
    notional_traded: float
    turnover: float
    entries: tuple[str, ...]
    exits: tuple[str, ...]
    forced_exits: dict[str, str]

    def traded(self) -> dict[str, float]:
        """Absolute traded notional per risky asset (cost-model input)."""
        return dict(self.traded_by_asset)


def rebalance(
    pre_trade: Mapping[str, float],
    target: TargetWeights,
    universe: TradableUniverse,
    execution_time: AwareDatetime,
) -> RebalanceRecord:
    if universe.date != target.session:
        raise AccountingError(f"universe {universe.date} != target session {target.session}")
    bad = sorted(a for a, w in target.weights.items() if w != 0 and a not in universe.assets)
    if bad:
        raise AccountingError(f"target weights on non-tradable assets {bad}")
    if abs(sum(pre_trade.values()) - 1.0) > 1e-6:
        raise AccountingError("pre-trade weights (with cash) must sum to 1")
    post = {a: w for a, w in target.weights.items() if abs(w) > _EPS}
    post[CASH] = target.cash_weight
    pre = {a: w for a, w in pre_trade.items() if abs(w) > _EPS or a == CASH}
    pre.setdefault(CASH, 0.0)
    risky = sorted((set(pre) | set(post)) - {CASH})
    traded = {
        a: abs(post.get(a, 0.0) - pre.get(a, 0.0))
        for a in risky
        if abs(post.get(a, 0.0) - pre.get(a, 0.0)) > _EPS
    }
    held_before = {a for a in risky if abs(pre.get(a, 0.0)) > _EPS}
    held_after = {a for a in risky if abs(post.get(a, 0.0)) > _EPS}
    forced = {
        a: str(getattr(universe.excluded.get(a), "value", "not in universe"))
        for a in sorted(held_before)
        if a not in universe.assets
    }
    notional = sum(traded.values())
    return RebalanceRecord(
        session=target.session,
        execution_time=execution_time,
        method=target.method,
        pre_weights=pre,
        post_weights=post,
        traded_by_asset=traded,
        notional_traded=notional,
        turnover=0.5 * notional,
        entries=tuple(sorted(held_after - held_before)),
        exits=tuple(sorted(held_before - held_after)),
        forced_exits=forced,
    )
