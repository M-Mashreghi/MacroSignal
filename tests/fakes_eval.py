"""Cached synthetic backtests shared by the Phase 7 evaluation tests."""

from __future__ import annotations

from datetime import date
from functools import lru_cache

from macrosignal.backtest.ablation import SuiteResult, run_suite, standard_suite
from macrosignal.backtest.costs import CostModel
from macrosignal.backtest.simulator import Simulator
from macrosignal.backtest.synthetic import SyntheticMarket, synthetic_contract
from macrosignal.config.models import CostSpec
from macrosignal.domain import CashReturnSpec, RiskFreeSpec
from macrosignal.portfolio.allocation import RebalanceSchedule, StaticAllocationSpec
from macrosignal.portfolio.cash import CashReturnSeries, cash_returns, risk_free_returns
from macrosignal.portfolio.validator import WeightConstraints
from macrosignal.signals.combined import ComponentWeights

START, END = date(2021, 1, 4), date(2023, 12, 29)
ZERO = CashReturnSpec(mode="zero")
RF_ZERO = RiskFreeSpec(mode="zero")
WEIGHTS = ComponentWeights(regime=0.5, surprise=0.25, trend=0.25)
STATIC = StaticAllocationSpec(name="60_40", weights={"SPY": 0.6, "TLT": 0.4})


@lru_cache(maxsize=1)
def market() -> SyntheticMarket:
    return SyntheticMarket(START, END, seed=5, gld_listing=date(2021, 7, 1))


def simulator(universe=None) -> Simulator:  # type: ignore[no-untyped-def]
    m = market()
    return Simulator(
        contract=synthetic_contract(),
        resolver=m.resolver,
        returns=m.returns(),
        cash=cash_returns(ZERO, m.calendar, START, END),
        universe=universe or m.universe,
        costs=CostModel.from_config(CostSpec(base_bps=5, stressed_bps=15)),
        constraints=WeightConstraints(),
        schedule=RebalanceSchedule(frequency="weekly"),
    )


@lru_cache(maxsize=1)
def suite() -> SuiteResult:
    members = standard_suite(market().components, WEIGHTS, STATIC, ZERO)
    return run_suite(simulator(), members, START, END)


def rf_zero() -> CashReturnSeries:
    return risk_free_returns(RF_ZERO, market().calendar, START, END)
