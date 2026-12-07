"""Transaction-cost and slippage model.

Costs are charged on **traded notional**: for each asset the absolute weight
change ``|w_target - w_pre_trade|`` (a fraction of portfolio value) at a
rebalance.  A :class:`CostScenario` declares, in basis points of traded
notional,

* ``commission_bps`` - fees / commissions,
* ``half_spread_bps`` - half the quoted bid-ask spread paid per trade,
* ``slippage_bps`` - market-impact / slippage allowance,

with optional per-asset overrides of the total rate.  Cash movements are free.

:class:`CostModel` holds named scenarios - at least ``base`` and ``stressed``
(:meth:`CostModel.from_config` maps ``costs.base_bps`` / ``costs.stressed_bps``
of a research config) - and :func:`gross_and_net` produces the gross return
series and one **separate** net series per scenario from the same gross
returns and traded notional, so gross results are never overwritten.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator


class CostScenario(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    commission_bps: float = Field(default=0.0, ge=0)
    half_spread_bps: float = Field(default=0.0, ge=0)
    slippage_bps: float = Field(default=0.0, ge=0)
    asset_overrides_bps: dict[str, float] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check(self) -> CostScenario:
        if any(v < 0 for v in self.asset_overrides_bps.values()):
            raise ValueError("cost overrides must be non-negative")
        return self

    @property
    def total_bps(self) -> float:
        return self.commission_bps + self.half_spread_bps + self.slippage_bps

    def rate(self, asset: str) -> float:
        """Cost per unit of traded notional for ``asset`` (decimal)."""
        return self.asset_overrides_bps.get(asset, self.total_bps) / 1e4

    def cost(self, traded: Mapping[str, float]) -> dict[str, float]:
        """Per-asset cost (fraction of portfolio value) for absolute traded notional."""
        out: dict[str, float] = {}
        for asset, notional in traded.items():
            if notional < 0:
                raise ValueError(f"{asset}: traded notional must be absolute (>= 0)")
            if asset != "CASH" and notional > 0:
                out[asset] = notional * self.rate(asset)
        return out


class CostModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    scenarios: tuple[CostScenario, ...]

    @model_validator(mode="after")
    def _check(self) -> CostModel:
        names = [s.name for s in self.scenarios]
        if len(set(names)) != len(names):
            raise ValueError("scenario names must be unique")
        if not {"base", "stressed"} <= set(names):
            raise ValueError("a cost model needs 'base' and 'stressed' scenarios")
        base, stressed = self.get("base"), self.get("stressed")
        if stressed.total_bps < base.total_bps:
            raise ValueError("stressed costs must not be below base costs")
        return self

    def get(self, name: str) -> CostScenario:
        for s in self.scenarios:
            if s.name == name:
                return s
        raise KeyError(name)

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(s.name for s in self.scenarios)

    @classmethod
    def from_config(cls, costs: Any, *, slippage_share: float = 0.0) -> CostModel:
        """Map a ``CostSpec`` (``base_bps``, ``stressed_bps``) to base / stressed scenarios.

        ``slippage_share`` splits each total between spread (``1 - share``) and
        slippage (``share``) for reporting; the total charged is unchanged.
        """
        if not 0.0 <= slippage_share <= 1.0:
            raise ValueError("slippage_share must be in [0, 1]")

        def scen(name: str, bps: float) -> CostScenario:
            return CostScenario(
                name=name,
                half_spread_bps=bps * (1 - slippage_share),
                slippage_bps=bps * slippage_share,
            )

        return cls(scenarios=(scen("base", costs.base_bps), scen("stressed", costs.stressed_bps)))

    def record(self) -> dict[str, Any]:
        return {"scenarios": [s.model_dump(mode="json") for s in self.scenarios]}


class ReturnPoint(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    session: date
    gross_return: float
    traded_notional: float
    costs: dict[str, float]
    net_returns: dict[str, float]


def gross_and_net(
    gross: Mapping[date, float],
    traded: Mapping[date, Mapping[str, float]],
    model: CostModel,
) -> list[ReturnPoint]:
    """Gross return per session plus a separate net return for every cost scenario.

    Costs of trades executed at the close of session ``d`` are charged to the
    return of ``d``: ``net = gross - cost`` (both as fractions of the value at
    the start of ``d``; the simulator passes traded notional in those units).
    """
    unknown = sorted(set(traded) - set(gross))
    if unknown:
        raise ValueError(f"trades on sessions without a gross return: {unknown[:3]}")
    out: list[ReturnPoint] = []
    for d in sorted(gross):
        t = dict(traded.get(d, {}))
        costs = {s.name: sum(s.cost(t).values()) for s in model.scenarios}
        out.append(
            ReturnPoint(
                session=d,
                gross_return=gross[d],
                traded_notional=sum(v for a, v in t.items() if a != "CASH"),
                costs=costs,
                net_returns={n: gross[d] - c for n, c in costs.items()},
            )
        )
    return out
