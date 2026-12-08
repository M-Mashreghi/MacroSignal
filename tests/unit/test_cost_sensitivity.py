"""Transaction-cost sensitivity (Task 7.6)."""

from __future__ import annotations

import pytest

from fakes_eval import rf_zero, suite
from macrosignal.evaluation.cost_sensitivity import cost_sensitivity
from macrosignal.evaluation.metrics import MetricsError

S = suite().results
RF = {d: v for d, v in rf_zero().as_dict().items() if v is not None}


def test_grid_reprices_declared_scenarios_exactly() -> None:
    cs = cost_sensitivity(S["signal_full"], RF, grid_bps=(0, 5, 15))
    by = {p.label: p for p in cs.points}
    assert by["0bps"].ann_return == pytest.approx(by["gross"].ann_return)
    assert by["5bps"].ann_return == pytest.approx(by["base"].ann_return, rel=1e-9)
    assert by["15bps"].total_return == pytest.approx(by["stressed"].total_return, rel=1e-9)
    anns = [by[k].ann_return for k in ("0bps", "5bps", "15bps")]
    assert anns == sorted(anns, reverse=True)
    assert by["15bps"].degradation_ann == pytest.approx(3 * by["5bps"].degradation_ann)
    assert cs.annual_turnover > 0 and "not re-run" in cs.note


def test_breakeven() -> None:
    cs = cost_sensitivity(S["signal_full"], RF)
    if cs.breakeven_bps_vs_zero is not None and cs.breakeven_bps_vs_zero > 0:
        be = cost_sensitivity(S["signal_full"], RF, grid_bps=(cs.breakeven_bps_vs_zero,))
        p = next(x for x in be.points if x.bps == cs.breakeven_bps_vs_zero)
        assert p.ann_return == pytest.approx(0.0, abs=1e-12)
    vs = cost_sensitivity(S["signal_full"], RF, benchmark=S["static"])
    assert vs.breakeven_bps_vs_benchmark is not None


def test_turnover_ordering_and_inputs() -> None:
    hi = cost_sensitivity(S["signal_full"], RF)
    lo = cost_sensitivity(S["static"], RF)
    assert hi.annual_turnover > lo.annual_turnover
    with pytest.raises(MetricsError):
        cost_sensitivity(S["static"], {})
