"""Benchmark and strategy-ablation backtests on identical conventions.

:func:`standard_suite` builds the comparison set required by
``BACKTEST_POLICY.md``:

* benchmarks - ``equal_weight``, ``static`` (declared allocation) and
  ``vol_target`` (the static allocation scaled to an ex-ante volatility target
  with covariance estimated from returns visible at the decision);
* ``signal_full`` - the combined transparent signal (regime + surprise +
  trend) mapped to a long / flat portfolio;
* ablations - ``no_regime``, ``no_surprise``, ``no_trend`` (one component's
  weight set to zero) and ``regime_only`` / ``surprise_only``.

:func:`run_suite` runs every member through **one** :class:`Simulator`, so
chronology, execution preset, universe, cash, constraints and cost scenarios
are identical across the comparison, and returns standardized
:class:`SuiteRow` summaries plus a long-format daily return table
(``session, strategy, gross, net_<scenario>``).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from macrosignal.backtest.gate import GateInput
from macrosignal.backtest.simulator import (
    DecisionContext,
    SimulationResult,
    Simulator,
    Strategy,
    StrategyDecision,
)
from macrosignal.domain import CashReturnSpec
from macrosignal.portfolio.allocation import StaticAllocationSpec, equal_weight, static_allocation
from macrosignal.portfolio.long_flat import LongFlatSettings, long_flat_weights
from macrosignal.portfolio.risk import RiskEstimationError, RiskSettings, estimate_covariance
from macrosignal.portfolio.vol_target import VolTargetSettings, vol_target
from macrosignal.signals.combined import ComponentWeights, combine, decomposition_rows
from macrosignal.signals.regime_score import RegimeAssetScore
from macrosignal.signals.surprise_score import SurpriseAssetScore
from macrosignal.signals.trend import TrendSignal

Kind = Literal["benchmark", "strategy", "ablation"]


class ComponentInputs(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    regime: dict[str, RegimeAssetScore] | None = None
    surprise: dict[str, SurpriseAssetScore] | None = None
    trend: dict[str, TrendSignal] | None = None
    inputs: tuple[GateInput, ...] = ()


ComponentProvider = Callable[[DecisionContext], ComponentInputs]


class SuiteMember(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, arbitrary_types_allowed=True)

    name: str
    kind: Kind
    description: str
    strategy: Any  # Strategy callable


def equal_weight_strategy(cash: CashReturnSpec) -> Strategy:
    def run(ctx: DecisionContext) -> StrategyDecision:
        return StrategyDecision(target=equal_weight(ctx.universe, cash))

    return run


def static_strategy_spec(spec: StaticAllocationSpec, cash: CashReturnSpec) -> Strategy:
    def run(ctx: DecisionContext) -> StrategyDecision:
        return StrategyDecision(target=static_allocation(ctx.universe, spec, cash))

    return run


def vol_target_strategy(
    spec: StaticAllocationSpec,
    cash: CashReturnSpec,
    vol: VolTargetSettings,
    risk: RiskSettings,
) -> Strategy:
    def run(ctx: DecisionContext) -> StrategyDecision:
        base = static_allocation(ctx.universe, spec, cash)
        try:
            est = estimate_covariance(
                ctx.visible_series(), ctx.execution_session, ctx.decision_time, risk
            )
        except RiskEstimationError:
            est = None
        target, diag = vol_target(base, est, vol)
        return StrategyDecision(target=target, info={"vol_target": diag.model_dump(mode="json")})

    return run


def signal_strategy(
    provider: ComponentProvider,
    weights: ComponentWeights,
    portfolio: LongFlatSettings,
    cash: CashReturnSpec,
) -> Strategy:
    def run(ctx: DecisionContext) -> StrategyDecision:
        comp = provider(ctx)
        scores = combine(
            ctx.decision_time,
            ctx.universe.assets,
            weights,
            regime=comp.regime,
            surprise=comp.surprise,
            trend=comp.trend,
        )
        target = long_flat_weights(
            {a: s.total for a, s in scores.items()}, ctx.universe, portfolio, cash
        )
        return StrategyDecision(
            target=target,
            inputs=comp.inputs,
            info={"decomposition": decomposition_rows(scores)},
        )

    return run


def standard_suite(
    provider: ComponentProvider,
    weights: ComponentWeights,
    static: StaticAllocationSpec,
    cash: CashReturnSpec,
    *,
    portfolio: LongFlatSettings | None = None,
    vol: VolTargetSettings | None = None,
    risk: RiskSettings | None = None,
) -> list[SuiteMember]:
    lf = portfolio or LongFlatSettings()
    vt = vol or VolTargetSettings(target_vol=0.10)
    rk = risk or RiskSettings(lookback=126, min_observations=40)
    w = weights

    def sig(name: str, kind: Kind, cw: ComponentWeights, desc: str) -> SuiteMember:
        return SuiteMember(
            name=name, kind=kind, description=desc, strategy=signal_strategy(provider, cw, lf, cash)
        )

    return [
        SuiteMember(
            name="equal_weight",
            kind="benchmark",
            description="1/N over tradable assets",
            strategy=equal_weight_strategy(cash),
        ),
        SuiteMember(
            name="static",
            kind="benchmark",
            description=f"static allocation {static.name}",
            strategy=static_strategy_spec(static, cash),
        ),
        SuiteMember(
            name="vol_target",
            kind="benchmark",
            description=f"{static.name} scaled to {vt.target_vol:.0%} ex-ante volatility",
            strategy=vol_target_strategy(static, cash, vt, rk),
        ),
        sig("signal_full", "strategy", w, "regime + surprise + trend, long / flat"),
        sig("no_regime", "ablation", w.model_copy(update={"regime": 0.0}), "regime weight 0"),
        sig("no_surprise", "ablation", w.model_copy(update={"surprise": 0.0}), "surprise weight 0"),
        sig("no_trend", "ablation", w.model_copy(update={"trend": 0.0}), "trend weight 0"),
        sig(
            "regime_only",
            "ablation",
            ComponentWeights(regime=w.regime, surprise=0.0, trend=0.0),
            "regime component only",
        ),
        sig(
            "surprise_only",
            "ablation",
            ComponentWeights(regime=0.0, surprise=w.surprise, trend=0.0),
            "surprise component only",
        ),
    ]


class SuiteRow(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    kind: Kind
    description: str
    preset: str
    start: date
    end: date
    n_sessions: int
    n_rebalances: int
    mean_turnover: float
    final_nav_gross: float
    final_nav_net: dict[str, float]
    total_cost: dict[str, float]


class SuiteResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    rows: tuple[SuiteRow, ...]
    results: dict[str, SimulationResult]

    def returns_table(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for name, res in self.results.items():
            for p in res.returns:
                out.append(
                    {
                        "session": p.session.isoformat(),
                        "strategy": name,
                        "gross": p.gross_return,
                        **{f"net_{k}": v for k, v in p.net_returns.items()},
                    }
                )
        return out


def _row(member: SuiteMember, res: SimulationResult, scenarios: Sequence[str]) -> SuiteRow:
    navs = {s: res.nav(s) for s in scenarios}
    gross = res.nav()
    turn = [r.turnover for r in res.rebalances]
    return SuiteRow(
        name=member.name,
        kind=member.kind,
        description=member.description,
        preset=res.preset,
        start=res.start,
        end=res.end,
        n_sessions=len(res.returns),
        n_rebalances=len(res.rebalances),
        mean_turnover=sum(turn) / len(turn) if turn else 0.0,
        final_nav_gross=gross[res.end],
        final_nav_net={s: navs[s][res.end] for s in scenarios},
        total_cost={s: sum(p.costs[s] for p in res.returns) for s in scenarios},
    )


def run_suite(
    simulator: Simulator, members: Sequence[SuiteMember], start: date, end: date
) -> SuiteResult:
    names = [m.name for m in members]
    if len(set(names)) != len(names):
        raise ValueError("suite member names must be unique")
    results: dict[str, SimulationResult] = {}
    rows: list[SuiteRow] = []
    sessions: list[date] | None = None
    for m in members:
        res = simulator.run(m.strategy, start, end)
        days = [p.session for p in res.returns]
        if sessions is None:
            sessions = days
        elif days != sessions:
            raise RuntimeError(f"{m.name}: chronology differs from the rest of the suite")
        results[m.name] = res
        rows.append(_row(m, res, simulator.costs.names))
    return SuiteResult(rows=tuple(rows), results=results)


def components_from_mapping(
    table: Mapping[date, ComponentInputs],
) -> ComponentProvider:
    """Provider from precomputed component inputs keyed by signal session."""

    def provide(ctx: DecisionContext) -> ComponentInputs:
        return table.get(ctx.timeline.signal_session, ComponentInputs())

    return provide
