"""Signal component attribution (regime / surprise / trend).

Methodology ("score-share attribution", transparent and reproducible):

* For each holding-period session ``d`` the holdings carried into ``d`` were
  set by the latest decision executed before ``d``; that decision stored the
  per-asset decomposition of the combined score
  (``<component>_weighted`` and ``total``).
* Each asset's return contribution ``w_a r_a`` is split across components in
  proportion to their weighted scores ``weighted_c / total`` (long / flat
  portfolios only hold assets with ``total > 0``).  Contributions of assets
  without a positive total (e.g. forced holdings) are ``unexplained``; cash
  earns ``cash``.
* ``regime + surprise + trend + cash + unexplained`` equals the portfolio's
  gross return in every session (checked).

Score shares measure what drove *the position*, not a causal effect; they are
therefore compared with component **ablations** (the same strategy re-run
with one component's weight set to zero): :func:`ablation_deltas` reports the
change in gross / net final NAV when a component is removed.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from typing import Any

from pydantic import BaseModel, ConfigDict

from macrosignal.backtest.accounting import CASH
from macrosignal.backtest.simulator import SimulationResult
from macrosignal.evaluation.metrics import holding_returns
from macrosignal.portfolio.returns import AssetReturnSeries

COMPONENTS = ("regime", "surprise", "trend")


class SessionAttribution(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    session: date
    gross_return: float
    contributions: dict[str, float]


class ComponentAttribution(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    method: str
    totals: dict[str, float]
    shares: dict[str, float]
    sessions: tuple[SessionAttribution, ...]


def component_attribution(
    result: SimulationResult, returns: Mapping[str, AssetReturnSeries]
) -> ComponentAttribution:
    rets = {a: s.as_dict() for a, s in returns.items()}
    daily = {x.session: x for x in result.daily}
    decisions = sorted(result.decisions, key=lambda x: x.execution_session)
    if not decisions or "decomposition" not in decisions[0].info:
        raise ValueError("result has no signal decomposition (not a combined-signal strategy)")
    out: list[SessionAttribution] = []
    idx = -1
    keys = (*COMPONENTS, "cash", "unexplained")
    for d in holding_returns(result):
        while idx + 1 < len(decisions) and decisions[idx + 1].execution_session < d:
            idx += 1
        decomp: dict[str, dict[str, Any]] = (
            {row["asset_id"]: row for row in decisions[idx].info["decomposition"]}
            if idx >= 0
            else {}
        )
        contrib = dict.fromkeys(keys, 0.0)
        for a, w in daily[d].start_weights.items():
            if a == CASH:
                contrib["cash"] += w * daily[d].cash_return
                continue
            c = w * rets[a][d]
            row = decomp.get(a)
            total = float(row["total"]) if row else 0.0
            if row is None or total <= 0:
                contrib["unexplained"] += c
                continue
            for comp in COMPONENTS:
                contrib[comp] += c * float(row[f"{comp}_weighted"]) / total
        gross = daily[d].gross_return
        if abs(sum(contrib.values()) - gross) > 1e-10:
            raise RuntimeError(f"{d}: attribution does not add up to the gross return")
        out.append(SessionAttribution(session=d, gross_return=gross, contributions=contrib))
    totals = {k: sum(s.contributions[k] for s in out) for k in keys}
    denom = sum(totals.values())
    return ComponentAttribution(
        method="score_share",
        totals=totals,
        shares={k: (v / denom if denom else 0.0) for k, v in totals.items()},
        sessions=tuple(out),
    )


class AblationDelta(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    ablation: str
    removed: str
    final_nav_gross_full: float
    final_nav_gross_ablation: float
    delta_gross: float
    delta_net: dict[str, float]


def ablation_deltas(
    full: SimulationResult, ablations: Mapping[str, SimulationResult]
) -> list[AblationDelta]:
    """NAV change when a component is removed (``no_<component>`` runs)."""
    out: list[AblationDelta] = []
    scen = sorted(full.returns[-1].net_returns)
    for name, res in sorted(ablations.items()):
        if res.start != full.start or res.end != full.end:
            raise ValueError(f"{name}: different chronology from the full strategy")
        out.append(
            AblationDelta(
                ablation=name,
                removed=name.removeprefix("no_"),
                final_nav_gross_full=full.nav()[full.end],
                final_nav_gross_ablation=res.nav()[res.end],
                delta_gross=full.nav()[full.end] - res.nav()[res.end],
                delta_net={s: full.nav(s)[full.end] - res.nav(s)[res.end] for s in scen},
            )
        )
    return out
