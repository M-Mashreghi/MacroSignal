"""Asset-universe ablation analysis (Task 7.8)."""

from __future__ import annotations

from datetime import date

import pytest

from fakes_eval import END, START, STATIC, WEIGHTS, ZERO, market, rf_zero, simulator
from macrosignal.backtest.ablation import standard_suite
from macrosignal.evaluation.universe_ablation import ablated_universe, universe_ablation
from macrosignal.portfolio.universe import ExclusionReason

M = market()
RF = {d: v for d, v in rf_zero().as_dict().items() if v is not None}
MEMBERS = [
    m
    for m in standard_suite(M.components, WEIGHTS, STATIC, ZERO)
    if m.name in ("equal_weight", "signal_full")
]


def test_ablated_universe_respects_lifecycle() -> None:
    u = ablated_universe(M.universe, ["TLT"])
    before = u(date(2021, 3, 1))
    assert before.assets == ("SPY",)
    assert before.excluded["TLT"] is ExclusionReason.ABLATED
    assert before.excluded["GLD"] is ExclusionReason.BEFORE_INCEPTION  # still not listed
    assert u(date(2022, 3, 1)).assets == ("SPY", "GLD")


def test_universe_ablation_rows() -> None:
    groups = {"equity": ["SPY"], "duration": ["TLT"], "gold": ["GLD"]}
    rows = universe_ablation(simulator, M.universe, groups, MEMBERS, START, END, RF)
    assert len(rows) == 6
    eq = {r.removed_group: r for r in rows if r.strategy == "equal_weight"}
    assert eq["gold"].removed_assets == ("GLD",)
    for r in rows:
        assert r.delta_ann_return == pytest.approx(r.ann_return - r.ann_return_full)
        if r.ann_return_full > 0 and r.ann_return <= 0:
            assert r.single_asset_dependence
    # removing an asset changes the result
    assert all(abs(r.delta_ann_return) > 0 for r in eq.values())
