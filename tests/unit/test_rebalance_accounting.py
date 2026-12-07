"""Turnover & rebalance accounting (Task 6.9)."""

from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from macrosignal.backtest.accounting import AccountingError, drift, rebalance
from macrosignal.backtest.costs import CostScenario
from macrosignal.domain import CashReturnSpec
from macrosignal.portfolio.allocation import TargetWeights
from macrosignal.portfolio.universe import ExclusionReason, TradableUniverse
from macrosignal.portfolio.validator import turnover

NY = ZoneInfo("America/New_York")
D = date(2026, 6, 2)
EXEC = datetime(2026, 6, 2, 16, tzinfo=NY)
CASH = CashReturnSpec(mode="zero")


def _target(weights: dict[str, float], cash: float) -> TargetWeights:
    return TargetWeights(session=D, method="t", weights=weights, cash_weight=cash, cash_policy=CASH)


def test_drift() -> None:
    r, w = drift({"SPY": 0.6, "TLT": 0.3, "CASH": 0.1}, {"SPY": 0.10, "TLT": -0.10}, 0.0)
    assert r == pytest.approx(0.03)
    assert w["SPY"] == pytest.approx(0.66 / 1.03) and sum(w.values()) == pytest.approx(1.0)
    with pytest.raises(AccountingError, match="without a return"):
        drift({"SPY": 0.5, "GLD": 0.5}, {"SPY": 0.0}, 0.0)


def test_rebalance_accounting_and_cost_feed() -> None:
    u = TradableUniverse(date=D, assets=("SPY", "TLT", "GLD"), excluded={})
    pre = {"SPY": 0.66, "TLT": 0.24, "CASH": 0.10}
    rec = rebalance(pre, _target({"SPY": 0.5, "GLD": 0.3}, 0.2), u, EXEC)
    assert rec.traded_by_asset == pytest.approx({"SPY": 0.16, "TLT": 0.24, "GLD": 0.3})
    assert rec.notional_traded == pytest.approx(0.70) and rec.turnover == pytest.approx(0.35)
    risky_pre = {a: w for a, w in pre.items() if a != "CASH"}
    assert rec.turnover == pytest.approx(turnover({"SPY": 0.5, "GLD": 0.3}, risky_pre))
    assert rec.entries == ("GLD",) and rec.exits == ("TLT",) and rec.forced_exits == {}
    assert rec.post_weights == {"SPY": 0.5, "GLD": 0.3, "CASH": 0.2}
    assert rec.execution_time == EXEC and rec.session == D
    s = CostScenario(name="base", slippage_bps=10)
    assert sum(s.cost(rec.traded()).values()) == pytest.approx(0.70 * 1e-3)


def test_forced_exit_when_asset_leaves_universe() -> None:
    u = TradableUniverse(
        date=D, assets=("SPY",), excluded={"TLT": ExclusionReason.AFTER_LAST_TRADABLE}
    )
    rec = rebalance({"SPY": 0.5, "TLT": 0.5, "CASH": 0.0}, _target({"SPY": 0.5}, 0.5), u, EXEC)
    assert rec.forced_exits == {"TLT": "after_last_tradable"} and rec.exits == ("TLT",)
    with pytest.raises(AccountingError, match="non-tradable"):
        rebalance({"SPY": 1.0, "CASH": 0.0}, _target({"TLT": 1.0}, 0.0), u, EXEC)


def test_input_checks() -> None:
    u = TradableUniverse(date=date(2026, 6, 3), assets=("SPY",), excluded={})
    with pytest.raises(AccountingError, match="universe"):
        rebalance({"CASH": 1.0}, _target({"SPY": 1.0}, 0.0), u, EXEC)
    u = TradableUniverse(date=D, assets=("SPY",), excluded={})
    with pytest.raises(AccountingError, match="sum to 1"):
        rebalance({"SPY": 0.5}, _target({"SPY": 1.0}, 0.0), u, EXEC)
    rec = rebalance({"CASH": 1.0}, _target({}, 1.0), u, EXEC)
    assert rec.notional_traded == 0 and rec.entries == () and rec.exits == ()
