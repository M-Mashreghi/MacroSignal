"""Daily portfolio execution simulator with explicit cash.

Close-to-close simulation of a strategy under a :class:`ReturnExecutionContract`:

1. **Earn.** Holdings carried from the previous close earn each session's
   research returns; uninvested capital earns the declared cash return (a
   missing cash return is an error, never a silent zero).  Weights drift.
2. **Decide.** On each scheduled signal session the decision timeline is
   resolved through the trading calendar (:func:`scheduled_timeline`).  The
   strategy receives a :class:`DecisionContext` - decision time, execution
   session, the tradable universe on the execution session, current weights
   and returns visible at the decision - and returns target weights plus the
   stamped inputs it used.  The **non-optional** availability gate checks
   those inputs against the decision time, and the unified weight validator
   checks the target (bounds, leverage, cash, turnover, tradability).
3. **Execute.** At the execution session's close the drifted holdings are
   rebalanced to the target (:func:`rebalance`); assets without a price on that
   session cannot be traded.  Positions in assets that stop being tradable are
   force-liquidated to cash at their last tradable close.
4. **Cost.** Traded notional feeds the cost model; gross and per-scenario net
   returns are produced separately.

Only close-fill presets (``next_session_close``, ``same_day_close``) are
supported by this daily close-to-close simulator; ``next_session_open`` needs
open-to-close returns and is refused explicitly.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime
from typing import Any

from pydantic import AwareDatetime, BaseModel, ConfigDict

from macrosignal.backtest.accounting import CASH, AccountingError, RebalanceRecord, drift, rebalance
from macrosignal.backtest.costs import CostModel, ReturnPoint, gross_and_net
from macrosignal.backtest.gate import AvailabilityGate, GateInput, GateRecord
from macrosignal.backtest.sessions import SessionResolver
from macrosignal.backtest.timeline import ResolvedTimeline, scheduled_timeline
from macrosignal.domain import CashReturnSpec, ReturnExecutionContract
from macrosignal.domain.execution import ExecutionPresetName
from macrosignal.portfolio.allocation import RebalanceSchedule, TargetWeights
from macrosignal.portfolio.cash import CashReturnSeries
from macrosignal.portfolio.returns import AssetReturnSeries
from macrosignal.portfolio.universe import TradableUniverse
from macrosignal.portfolio.validator import WeightConstraints, require_valid


class SimulationError(RuntimeError):
    """The simulation cannot proceed without violating its contract."""


class DecisionContext:
    """What a strategy may see at one decision."""

    def __init__(
        self,
        timeline: ResolvedTimeline,
        universe: TradableUniverse,
        weights: Mapping[str, float],
        returns: Mapping[str, AssetReturnSeries],
        resolver: SessionResolver,
    ) -> None:
        self.timeline = timeline
        self.universe = universe
        self.current_weights = dict(weights)
        self._returns = returns
        self._resolver = resolver

    @property
    def decision_time(self) -> datetime:
        return self.timeline.decision_time

    @property
    def execution_session(self) -> date:
        return self.timeline.execution_session

    def visible_returns(self, asset: str) -> dict[date, float]:
        """Research returns of sessions whose close is at or before the decision."""
        series = self._returns.get(asset)
        if series is None:
            return {}
        t = self.decision_time
        return {d: r for d, r in series.as_dict().items() if self._resolver.close_time(d) <= t}

    def visible_series(self) -> dict[str, AssetReturnSeries]:
        """Return series truncated to sessions closed by the decision time."""
        t = self.decision_time
        return {
            a: s.model_copy(
                update={
                    "returns": tuple(
                        r for r in s.returns if self._resolver.close_time(r.session) <= t
                    )
                }
            )
            for a, s in self._returns.items()
        }


class StrategyDecision(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, arbitrary_types_allowed=True)

    target: TargetWeights
    inputs: tuple[GateInput, ...] = ()
    info: dict[str, Any] = {}


Strategy = Callable[[DecisionContext], StrategyDecision]


class DailyRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    session: date
    gross_return: float
    cash_return: float
    start_weights: dict[str, float]
    end_weights: dict[str, float]
    rebalanced: bool


class DecisionRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    signal_session: date
    decision_time: AwareDatetime
    execution_session: date
    execution_time: AwareDatetime
    method: str
    target: dict[str, float]
    gate: GateRecord
    info: dict[str, Any]


class SimulationResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    preset: str
    start: date
    end: date
    daily: tuple[DailyRecord, ...]
    decisions: tuple[DecisionRecord, ...]
    rebalances: tuple[RebalanceRecord, ...]
    returns: tuple[ReturnPoint, ...]

    def gross(self) -> dict[date, float]:
        return {p.session: p.gross_return for p in self.returns}

    def net(self, scenario: str) -> dict[date, float]:
        return {p.session: p.net_returns[scenario] for p in self.returns}

    def nav(self, scenario: str | None = None) -> dict[date, float]:
        nav, out = 1.0, {}
        for p in self.returns:
            nav *= 1.0 + (p.gross_return if scenario is None else p.net_returns[scenario])
            out[p.session] = nav
        return out


def _price_days(series: AssetReturnSeries) -> set[date]:
    out: set[date] = set()
    for r in series.returns:
        out.add(r.session)
        out.add(r.previous_session)
    return out


class Simulator:
    def __init__(
        self,
        contract: ReturnExecutionContract,
        resolver: SessionResolver,
        returns: Mapping[str, AssetReturnSeries],
        cash: CashReturnSeries,
        universe: Callable[[date], TradableUniverse],
        costs: CostModel,
        constraints: WeightConstraints,
        schedule: RebalanceSchedule,
    ) -> None:
        if contract.preset.name is ExecutionPresetName.NEXT_SESSION_OPEN:
            raise SimulationError(
                "next_session_open needs open-to-close returns; the daily close-to-close "
                "simulator supports next_session_close and same_day_close"
            )
        if cash.mode != contract.cash.mode.value:
            raise SimulationError(
                f"cash series mode {cash.mode!r} != contract cash {contract.cash.mode.value!r}"
            )
        if cash.proxy_series_id != contract.cash.proxy_series_id:
            raise SimulationError("cash series is not the contract's cash proxy")
        for a, s in returns.items():
            if s.spec != contract.research_return:
                raise SimulationError(f"{a}: research returns use a different spec")
        self.contract = contract
        self.resolver = resolver
        self.returns = returns
        self.cash = cash.as_dict()
        self.universe = universe
        self.costs = costs
        self.constraints = constraints
        self.schedule = schedule
        self._prices = {a: _price_days(s) for a, s in returns.items()}
        self._ret = {a: s.as_dict() for a, s in returns.items()}

    def run(self, strategy: Strategy, start: date, end: date) -> SimulationResult:
        sessions = self.resolver.sessions(start, end)
        if len(sessions) < 2:
            raise SimulationError("need at least two sessions")
        signal_days = set(self.schedule.sessions(self.resolver.calendar, start, end))
        gate = AvailabilityGate()
        weights: dict[str, float] = {CASH: 1.0}
        pending: dict[date, tuple[TargetWeights, ResolvedTimeline]] = {}
        daily: list[DailyRecord] = []
        decisions: list[DecisionRecord] = []
        rebalances: list[RebalanceRecord] = []
        gross: dict[date, float] = {}
        traded: dict[date, dict[str, float]] = {}
        for i, d in enumerate(sessions):
            start_w = dict(weights)
            r_p, c_r = 0.0, 0.0
            if i > 0:
                c = self.cash.get(d)
                if c is None:
                    raise SimulationError(
                        f"no cash return for {d} (declared {self.cash and 'cash'})"
                    )
                c_r = c
                rets = {a: v[d] for a, v in self._ret.items() if d in v}
                try:
                    r_p, weights = drift(weights, rets, c_r)
                except AccountingError as exc:
                    raise SimulationError(f"{d}: {exc}") from exc
            # Decide (signals formed on d; same-day presets execute at d's close).
            if (
                d in signal_days
                and d != sessions[-1]
                or (
                    d in signal_days
                    and self.contract.preset.name is ExecutionPresetName.SAME_DAY_CLOSE
                )
            ):
                tl = scheduled_timeline(d, self.contract.preset, self.resolver)
                if tl.execution_session <= sessions[-1]:
                    uni = self.universe(tl.execution_session)
                    ctx = DecisionContext(tl, uni, weights, self.returns, self.resolver)
                    dec = strategy(ctx)
                    rec = gate.check(tl.decision_time, dec.inputs)
                    if dec.target.session != tl.execution_session:
                        raise SimulationError(
                            f"target for {dec.target.session}, execution is {tl.execution_session}"
                        )
                    require_valid(
                        dec.target, uni, self.constraints, {k: v for k, v in weights.items()}
                    )
                    pending[tl.execution_session] = (dec.target, tl)
                    decisions.append(
                        DecisionRecord(
                            signal_session=d,
                            decision_time=tl.decision_time,
                            execution_session=tl.execution_session,
                            execution_time=tl.execution_time,
                            method=dec.target.method,
                            target={**dec.target.weights, CASH: dec.target.cash_weight},
                            gate=rec,
                            info=dec.info,
                        )
                    )
            # Execute at d's close.
            rebalanced = False
            target: TargetWeights | None = None
            exec_time = self.resolver.close_time(d)
            if d in pending:
                target, tl = pending.pop(d)
                exec_time = tl.execution_time
            else:
                nxt = self.resolver.next_session(d)
                leaving = [
                    a
                    for a, w in weights.items()
                    if a != CASH and w != 0 and a not in self.universe(nxt).assets
                ]
                if leaving:
                    keep = {a: w for a, w in weights.items() if a not in leaving and a != CASH}
                    target = TargetWeights(
                        session=d,
                        method="forced_exit",
                        weights=keep,
                        cash_weight=1.0 - sum(keep.values()),
                        cash_policy=self.contract.cash,
                        notes=(f"liquidated {sorted(leaving)} before leaving the universe",),
                    )
            if target is not None:
                uni = self.universe(d)
                changed = {
                    a
                    for a in set(target.weights) | (set(weights) - {CASH})
                    if abs(target.weights.get(a, 0.0) - weights.get(a, 0.0)) > 1e-12
                }
                no_price = sorted(a for a in changed if d not in self._prices.get(a, set()))
                if no_price:
                    raise SimulationError(f"{d}: no execution price for {no_price}")
                try:
                    rb = rebalance(weights, target, uni, exec_time)
                except AccountingError as exc:
                    raise SimulationError(f"{d}: {exc}") from exc
                rebalances.append(rb)
                weights = dict(rb.post_weights)
                rebalanced = True
                traded[d] = {a: v * (1.0 + r_p) for a, v in rb.traded().items()}
            # The first session has no holding period (start all cash): its return is 0.
            gross[d] = r_p
            daily.append(
                DailyRecord(
                    session=d,
                    gross_return=r_p,
                    cash_return=c_r,
                    start_weights=start_w,
                    end_weights=dict(weights),
                    rebalanced=rebalanced,
                )
            )
        points = gross_and_net(gross, traded, self.costs)
        return SimulationResult(
            preset=self.contract.preset.name.value,
            start=sessions[0],
            end=sessions[-1],
            daily=tuple(daily),
            decisions=tuple(decisions),
            rebalances=tuple(rebalances),
            returns=tuple(points),
        )


def static_strategy(
    weights: Mapping[str, float], cash_policy: CashReturnSpec, method: str = "static"
) -> Strategy:
    """Helper strategy: fixed weights over the assets tradable at execution (rest cash)."""

    def run(ctx: DecisionContext) -> StrategyDecision:
        w = {a: v for a, v in weights.items() if a in ctx.universe.assets}
        return StrategyDecision(
            target=TargetWeights(
                session=ctx.execution_session,
                method=method,
                weights=w,
                cash_weight=1.0 - sum(w.values()),
                cash_policy=cash_policy,
            )
        )

    return run


__all__: Sequence[str] = (
    "DecisionContext",
    "SimulationError",
    "SimulationResult",
    "Simulator",
    "StrategyDecision",
    "static_strategy",
)
