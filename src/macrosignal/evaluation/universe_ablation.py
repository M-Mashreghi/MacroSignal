"""Asset-universe ablation analysis.

Each asset group (e.g. one role or one proxy instrument) is removed in turn
and the same strategies are re-run on otherwise identical settings.  The
ablated universe is derived from the real lifecycle-aware universe on every
session (:func:`ablated_universe`): removed assets are excluded with reason
``ablated``, every other asset keeps its actual tradable window, so nothing is
backfilled before inception.

:func:`universe_ablation` reports, per strategy and removed group, the
annualized net return, Sharpe and final NAV next to the full-universe run and
their differences, plus a ``single_asset_dependence`` flag when removing one
group flips the sign of a positive annualized return or cuts it by more than
``dependence_threshold`` (default 50%).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import date

from pydantic import BaseModel, ConfigDict

from macrosignal.backtest.ablation import SuiteMember
from macrosignal.backtest.simulator import SimulationResult, Simulator
from macrosignal.evaluation.metrics import compute_metrics, holding_returns
from macrosignal.portfolio.universe import ExclusionReason, TradableUniverse

UniverseFn = Callable[[date], TradableUniverse]


def ablated_universe(base: UniverseFn, removed: Sequence[str]) -> UniverseFn:
    drop = set(removed)

    def resolve(d: date) -> TradableUniverse:
        u = base(d)
        excluded = dict(u.excluded)
        for a in drop:
            excluded[a] = ExclusionReason.ABLATED
        return TradableUniverse(
            date=u.date, assets=tuple(a for a in u.assets if a not in drop), excluded=excluded
        )

    return resolve


class AblationRow(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    strategy: str
    removed_group: str
    removed_assets: tuple[str, ...]
    scenario: str
    ann_return: float
    sharpe: float | None
    final_nav: float
    ann_return_full: float
    sharpe_full: float | None
    delta_ann_return: float
    single_asset_dependence: bool


def _summary(
    res: SimulationResult, rf: Mapping[date, float], scenario: str
) -> tuple[float, float | None, float]:
    days = holding_returns(res)
    series = res.gross() if scenario == "gross" else res.net(scenario)
    m = compute_metrics({d: series[d] for d in days}, rf)
    nav = res.nav(None if scenario == "gross" else scenario)
    ann = sum(series[d] for d in days) / len(days) * 252
    return ann, m.sharpe, nav[res.end]


def universe_ablation(
    make_simulator: Callable[[UniverseFn], Simulator],
    base_universe: UniverseFn,
    groups: Mapping[str, Sequence[str]],
    members: Sequence[SuiteMember],
    start: date,
    end: date,
    risk_free: Mapping[date, float],
    *,
    scenario: str = "base",
    dependence_threshold: float = 0.5,
) -> list[AblationRow]:
    out: list[AblationRow] = []
    full_sim = make_simulator(base_universe)
    for m in members:
        full = full_sim.run(m.strategy, start, end)
        f_ann, f_sh, _ = _summary(full, risk_free, scenario)
        for group, assets in groups.items():
            res = make_simulator(ablated_universe(base_universe, assets)).run(
                m.strategy, start, end
            )
            if [p.session for p in res.returns] != [p.session for p in full.returns]:
                raise RuntimeError(f"{m.name}/{group}: chronology differs from the full run")
            ann, sh, nav = _summary(res, risk_free, scenario)
            dependent = f_ann > 0 and (ann <= 0 or ann < (1 - dependence_threshold) * f_ann)
            out.append(
                AblationRow(
                    strategy=m.name,
                    removed_group=group,
                    removed_assets=tuple(assets),
                    scenario=scenario,
                    ann_return=ann,
                    sharpe=sh,
                    final_nav=nav,
                    ann_return_full=f_ann,
                    sharpe_full=f_sh,
                    delta_ann_return=ann - f_ann,
                    single_asset_dependence=bool(dependent),
                )
            )
    return out
