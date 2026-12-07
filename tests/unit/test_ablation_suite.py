"""Benchmark & strategy ablation backtests (Task 6.11)."""

from __future__ import annotations

from datetime import date

import pytest

from fakes_backtest import (
    CAL,
    RESOLVER,
    START,
    contract,
    returns,
    synthetic_components,
    universe_fn,
)
from macrosignal.backtest.ablation import run_suite, standard_suite
from macrosignal.backtest.costs import CostModel
from macrosignal.backtest.simulator import Simulator
from macrosignal.config.models import CostSpec
from macrosignal.domain import CashReturnSpec
from macrosignal.portfolio.allocation import RebalanceSchedule, StaticAllocationSpec
from macrosignal.portfolio.cash import cash_returns
from macrosignal.portfolio.validator import WeightConstraints
from macrosignal.signals.combined import ComponentWeights

END = date(2025, 6, 30)
ZERO = CashReturnSpec(mode="zero")
SIM = Simulator(
    contract=contract(),
    resolver=RESOLVER,
    returns=returns(),
    cash=cash_returns(ZERO, CAL, START, END),
    universe=universe_fn(),
    costs=CostModel.from_config(CostSpec(base_bps=5, stressed_bps=15)),
    constraints=WeightConstraints(),
    schedule=RebalanceSchedule(frequency="weekly"),
)
MEMBERS = standard_suite(
    synthetic_components,
    ComponentWeights(regime=0.5, surprise=0.25, trend=0.25),
    StaticAllocationSpec(name="60_40", weights={"SPY": 0.6, "TLT": 0.4}),
    ZERO,
)


@pytest.fixture(scope="module")
def suite():  # type: ignore[no-untyped-def]
    return run_suite(SIM, MEMBERS, START, END)


def test_suite_members(suite) -> None:  # type: ignore[no-untyped-def]
    names = [r.name for r in suite.rows]
    assert names == [
        "equal_weight",
        "static",
        "vol_target",
        "signal_full",
        "no_regime",
        "no_surprise",
        "no_trend",
        "regime_only",
        "surprise_only",
    ]
    kinds = {r.name: r.kind for r in suite.rows}
    assert kinds["static"] == "benchmark" and kinds["signal_full"] == "strategy"
    assert kinds["no_surprise"] == "ablation"


def test_identical_conventions(suite) -> None:  # type: ignore[no-untyped-def]
    rows = suite.rows
    assert {(r.preset, r.start, r.end, r.n_sessions) for r in rows} == {
        ("next_session_close", START, END, rows[0].n_sessions)
    }
    for r in rows:
        assert r.final_nav_net["stressed"] <= r.final_nav_net["base"] <= r.final_nav_gross
        assert r.total_cost["stressed"] == pytest.approx(3 * r.total_cost["base"])


def test_ablations_change_the_portfolio(suite) -> None:  # type: ignore[no-untyped-def]
    res = suite.results
    full = [d.target for d in res["signal_full"].decisions]
    assert full != [d.target for d in res["no_regime"].decisions]
    assert full != [d.target for d in res["no_surprise"].decisions]
    # surprise-only tilts to GLD only, once GLD is tradable
    so = [d.target for d in res["surprise_only"].decisions]
    assert all(set(t) <= {"GLD", "CASH"} for t in so)
    assert any(t.get("GLD", 0) > 0 for t in so)
    # decomposition is kept for the audit trail
    assert "decomposition" in res["signal_full"].decisions[-1].info
    assert res["vol_target"].decisions[-1].info["vol_target"]["target_vol"] == 0.10


def test_standardized_return_table(suite) -> None:  # type: ignore[no-untyped-def]
    table = suite.returns_table()
    assert set(table[0]) == {"session", "strategy", "gross", "net_base", "net_stressed"}
    assert len(table) == sum(r.n_sessions for r in suite.rows)


def test_duplicate_names_rejected() -> None:
    with pytest.raises(ValueError, match="unique"):
        run_suite(SIM, [MEMBERS[0], MEMBERS[0]], START, END)
