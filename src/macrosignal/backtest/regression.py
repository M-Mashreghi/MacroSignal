"""Deterministic end-to-end backtest regression fixture.

:func:`run_regression_scenario` runs a small, frozen, fully synthetic backtest
(2022-2023, weekly rebalance, ``next_session_close``, base 5 / stressed 15 bps,
benchmark + signal + ablation suite) and :func:`fingerprint` reduces it to
stable numbers (final NAVs, costs, turnover, rebalance counts, rounded to
``DECIMALS``) plus a hash of the rounded daily return table.

The expected fingerprint is stored in ``tests/regression/fixtures/
backtest_regression.json`` under ``BACKTEST_FIXTURE_VERSION``.  CI fails on any
unexplained drift.  When behaviour changes on purpose, bump
``BACKTEST_FIXTURE_VERSION`` and run::

    python -m macrosignal.backtest.regression --write \\
        tests/regression/fixtures/backtest_regression.json

``--write`` refuses to change the fingerprint of an existing version, so an
intended change always needs a deliberate version bump (old versions stay in
the file as history).
"""

from __future__ import annotations

import argparse
import json
from datetime import date
from pathlib import Path
from typing import Any

from macrosignal.backtest.ablation import SuiteResult, run_suite, standard_suite
from macrosignal.backtest.costs import CostModel, CostScenario
from macrosignal.backtest.simulator import Simulator
from macrosignal.backtest.synthetic import SyntheticMarket, synthetic_contract
from macrosignal.domain import CashReturnSpec
from macrosignal.domain.execution import CashReturnMode
from macrosignal.domain.manifest import stable_hash
from macrosignal.portfolio.allocation import RebalanceSchedule, StaticAllocationSpec
from macrosignal.portfolio.cash import cash_returns
from macrosignal.portfolio.validator import WeightConstraints
from macrosignal.signals.combined import ComponentWeights

BACKTEST_FIXTURE_VERSION = 1
DECIMALS = 10
START, END = date(2022, 1, 3), date(2023, 12, 29)


def run_regression_scenario() -> SuiteResult:
    market = SyntheticMarket(START, END, seed=11, gld_listing=date(2022, 7, 1))
    zero = CashReturnSpec(mode=CashReturnMode.ZERO)
    sim = Simulator(
        contract=synthetic_contract(),
        resolver=market.resolver,
        returns=market.returns(),
        cash=cash_returns(zero, market.calendar, START, END),
        universe=market.universe,
        costs=CostModel(
            scenarios=(
                CostScenario(name="base", half_spread_bps=3, slippage_bps=2),
                CostScenario(name="stressed", half_spread_bps=9, slippage_bps=6),
            )
        ),
        constraints=WeightConstraints(),
        schedule=RebalanceSchedule(frequency="weekly"),
    )
    members = standard_suite(
        market.components,
        ComponentWeights(regime=0.5, surprise=0.25, trend=0.25),
        StaticAllocationSpec(name="60_40", weights={"SPY": 0.6, "TLT": 0.4}),
        zero,
    )
    return run_suite(sim, members, START, END)


def _r(x: float) -> float:
    return round(float(x), DECIMALS)


def fingerprint(suite: SuiteResult) -> dict[str, Any]:
    strategies = {
        row.name: {
            "n_sessions": row.n_sessions,
            "n_rebalances": row.n_rebalances,
            "mean_turnover": _r(row.mean_turnover),
            "final_nav_gross": _r(row.final_nav_gross),
            "final_nav_net": {k: _r(v) for k, v in sorted(row.final_nav_net.items())},
            "total_cost": {k: _r(v) for k, v in sorted(row.total_cost.items())},
        }
        for row in suite.rows
    }
    table = [
        {k: (_r(v) if isinstance(v, float) else v) for k, v in r.items()}
        for r in suite.returns_table()
    ]
    return {"strategies": strategies, "daily_returns_hash": stable_hash(table)}


def write_fixture(path: Path) -> dict[str, Any]:
    current = fingerprint(run_regression_scenario())
    data: dict[str, Any] = (
        json.loads(path.read_text("utf-8")) if path.exists() else {"versions": {}}
    )
    key = str(BACKTEST_FIXTURE_VERSION)
    stored = data["versions"].get(key)
    if stored is not None and stored != current:
        raise SystemExit(
            f"fixture version {key} already exists with a different fingerprint; bump "
            "BACKTEST_FIXTURE_VERSION to record an intended change"
        )
    data["versions"][key] = current
    data["current_version"] = BACKTEST_FIXTURE_VERSION
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", "utf-8")
    return current


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--write", type=Path, help="fixture JSON to (re)write")
    args = parser.parse_args(argv)
    if args.write:
        write_fixture(args.write)
        print(f"wrote fixture version {BACKTEST_FIXTURE_VERSION} to {args.write}")
    else:
        print(json.dumps(fingerprint(run_regression_scenario()), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
