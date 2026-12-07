"""Portfolio execution simulator with cash (Task 6.10)."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from fakes_backtest import (
    CAL,
    METADATA,
    RESOLVER,
    START,
    contract,
    returns,
    universe_fn,
)
from macrosignal.backtest.costs import CostModel
from macrosignal.backtest.gate import AvailabilityGateError, GateInput
from macrosignal.backtest.simulator import (
    DecisionContext,
    SimulationError,
    Simulator,
    StrategyDecision,
    static_strategy,
)
from macrosignal.config.models import CostSpec
from macrosignal.domain import CashReturnSpec
from macrosignal.portfolio.allocation import RebalanceSchedule, TargetWeights
from macrosignal.portfolio.cash import RatePoint, cash_returns
from macrosignal.portfolio.validator import WeightConstraints, WeightValidationError

RET = returns()
ZERO = CashReturnSpec(mode="zero")
END = date(2024, 12, 31)
CASH0 = cash_returns(ZERO, CAL, START, END)
COSTS = CostModel.from_config(CostSpec(base_bps=5, stressed_bps=15))
FREE = CostModel.from_config(CostSpec(base_bps=0, stressed_bps=0))


def _sim(**kw):  # type: ignore[no-untyped-def]
    args = dict(
        contract=contract(),
        resolver=RESOLVER,
        returns=RET,
        cash=CASH0,
        universe=universe_fn(),
        costs=COSTS,
        constraints=WeightConstraints(),
        schedule=RebalanceSchedule(frequency="monthly"),
    )
    args.update(kw)
    return Simulator(**args)


def test_static_portfolio_returns_match_hand_computation() -> None:
    res = _sim(costs=FREE).run(static_strategy({"SPY": 0.6, "TLT": 0.4}, ZERO), START, END)
    d0 = res.decisions[0]
    assert d0.signal_session == date(2024, 1, 2) and d0.execution_session == date(2024, 1, 3)
    assert d0.decision_time == CAL.session_close(date(2024, 1, 2))
    assert res.daily[0].session == START and res.daily[0].gross_return == 0.0  # no holding yet
    first = res.daily[1]
    assert first.session == date(2024, 1, 3) and first.gross_return == 0.0  # all cash until fill
    assert first.end_weights == {"SPY": 0.6, "TLT": 0.4, "CASH": 0.0}
    second = res.daily[2]
    spy, tlt = RET["SPY"].as_dict()[second.session], RET["TLT"].as_dict()[second.session]
    assert second.gross_return == pytest.approx(0.6 * spy + 0.4 * tlt)
    assert res.net("base") == res.gross()  # zero costs
    assert res.nav()[END] == pytest.approx(
        __import__("math").prod(1 + r for r in res.gross().values())
    )
    # Monthly decisions, each filled at the next session's close.
    assert all(
        r.execution_session == RESOLVER.next_session(r.signal_session) for r in res.decisions
    )


def test_costs_produce_separate_net_series() -> None:
    res = _sim().run(static_strategy({"SPY": 0.6, "TLT": 0.4}, ZERO), START, END)
    g, b, s = res.gross(), res.net("base"), res.net("stressed")
    fill = date(2024, 1, 3)
    assert g[fill] - b[fill] == pytest.approx(1.0 * 5e-4)  # 100% bought from cash
    assert g[fill] - s[fill] == pytest.approx(1.0 * 15e-4)
    reb = [r for r in res.rebalances if r.session > fill]
    assert reb and all(r.turnover > 0 for r in reb)  # drift is traded back monthly
    assert res.nav("stressed")[END] < res.nav("base")[END] < res.nav()[END]


def test_lifecycle_and_validator_block_untradable_assets() -> None:
    res = _sim().run(static_strategy({"SPY": 0.4, "TLT": 0.3, "GLD": 0.3}, ZERO), START, END)
    before = [r for r in res.decisions if r.execution_session < METADATA["GLD"].first_tradable_date]
    after = [r for r in res.decisions if r.execution_session >= METADATA["GLD"].first_tradable_date]
    assert before and all("GLD" not in r.target for r in before)
    assert after and all(r.target.get("GLD") == 0.3 for r in after)

    def forced_gld(ctx: DecisionContext) -> StrategyDecision:
        return StrategyDecision(
            target=TargetWeights(
                session=ctx.execution_session,
                method="bad",
                weights={"GLD": 1.0},
                cash_weight=0.0,
                cash_policy=ZERO,
            )
        )

    with pytest.raises(WeightValidationError, match="tradability"):
        _sim().run(forced_gld, START, END)


def test_gate_blocks_future_inputs() -> None:
    def peeking(ctx: DecisionContext) -> StrategyDecision:
        late = GateInput(
            source="fred_alfred",
            feature="PAYEMS",
            available_at=ctx.decision_time + timedelta(hours=1),
        )
        base = static_strategy({"SPY": 1.0}, ZERO)(ctx)
        return base.model_copy(update={"inputs": (late,)})

    with pytest.raises(AvailabilityGateError, match="PAYEMS"):
        _sim().run(peeking, START, END)


def test_visible_returns_stop_at_decision() -> None:
    seen: list[tuple[datetime, date]] = []

    def probe(ctx: DecisionContext) -> StrategyDecision:
        vis = ctx.visible_returns("SPY")
        if vis:
            seen.append((ctx.decision_time, max(vis)))
        return static_strategy({"SPY": 1.0}, ZERO)(ctx)

    _sim(contract=contract("same_day_close")).run(probe, START, END)
    assert seen and all(CAL.session_close(last) <= t for t, last in seen)
    assert all(last < t.date() for t, last in seen)  # same-day close is not yet known


def test_cash_proxy_and_missing_cash() -> None:
    proxy = CashReturnSpec(mode="proxy", proxy_series_id="DTB3")
    c = contract().model_copy(update={"cash": proxy})
    rates = [
        RatePoint(
            observation_date=date(2023, 12, 29),
            annual_rate_pct=5.0,
            available_at=CAL.session_close(date(2023, 12, 29)),
            source_id="DTB3",
        )
    ]
    series = cash_returns(proxy, CAL, START, END, rates)
    cash_only = static_strategy({}, proxy)
    res = _sim(contract=c, cash=series).run(cash_only, START, END)
    assert all(
        p.gross_return == pytest.approx(p2.cash_return)
        for p, p2 in zip(res.returns[1:], series.periods, strict=True)
    )
    assert res.nav()[END] == pytest.approx(
        __import__("math").prod(1 + p.cash_return for p in series.periods)  # type: ignore[operator]
    )
    with pytest.raises(SimulationError, match="cash series mode"):
        _sim(contract=c).run(cash_only, START, END)
    late = [
        r.model_copy(update={"available_at": CAL.session_close(date(2024, 3, 1))}) for r in rates
    ]
    with pytest.raises(SimulationError, match="no cash return"):
        _sim(contract=c, cash=cash_returns(proxy, CAL, START, END, late)).run(cash_only, START, END)


def test_forced_exit_and_missing_prices() -> None:
    meta = {
        **METADATA,
        "TLT": METADATA["TLT"].model_copy(update={"last_tradable_date": date(2024, 6, 14)}),
    }
    res = _sim(universe=universe_fn(meta)).run(
        static_strategy({"SPY": 0.5, "TLT": 0.5}, ZERO), START, END
    )
    forced = [r for r in res.rebalances if r.method == "forced_exit"]
    assert [r.session for r in forced] == [date(2024, 6, 14)]
    assert forced[0].exits == ("TLT",)
    assert all("TLT" not in d.end_weights for d in res.daily if d.session >= date(2024, 6, 14))
    gap = RET["SPY"].model_copy(
        update={"returns": tuple(r for r in RET["SPY"].returns if r.session != date(2024, 2, 6))}
    )
    with pytest.raises(SimulationError, match="without a return"):
        _sim(returns={**RET, "SPY": gap}).run(static_strategy({"SPY": 1.0}, ZERO), START, END)


def test_open_preset_is_refused() -> None:
    with pytest.raises(SimulationError, match="next_session_open"):
        _sim(contract=contract("next_session_open"))
