"""Performance metrics with explicit risk-free policy (Task 7.1)."""

from __future__ import annotations

import math
from datetime import date, timedelta

import numpy as np
import pytest

from fakes_eval import RF_ZERO, market, rf_zero, suite
from macrosignal.domain import RiskFreeSpec
from macrosignal.evaluation.metrics import (
    MetricsError,
    compute_metrics,
    drawdown_series,
    strategy_metrics,
)
from macrosignal.portfolio.cash import RatePoint, risk_free_returns

DAYS = [date(2026, 1, 1) + timedelta(days=i) for i in range(4)]


def test_hand_computed_metrics() -> None:
    r = {d: v for d, v in zip(DAYS, [0.01, -0.02, 0.03, 0.0], strict=True)}
    rf = dict.fromkeys(DAYS, 0.0)
    m = compute_metrics(r, rf, periods_per_year=4)
    assert m.total_return == pytest.approx(1.01 * 0.98 * 1.03 - 1)
    assert m.cagr == pytest.approx(m.total_return)  # exactly one "year"
    arr = np.array([0.01, -0.02, 0.03, 0.0])
    assert m.ann_vol == pytest.approx(arr.std(ddof=1) * 2)
    assert m.sharpe == pytest.approx(arr.mean() / arr.std(ddof=1) * 2)
    assert m.sortino == pytest.approx(arr.mean() / math.sqrt(0.02**2 / 4) * 2)
    assert m.max_drawdown == pytest.approx(-0.02)
    assert m.calmar == pytest.approx(m.cagr / 0.02)
    assert m.hit_rate == 0.5
    assert drawdown_series([0.1, -0.5, 0.5]) == pytest.approx([0.0, -0.5, -0.25])


def test_risk_free_is_explicit() -> None:
    r = {d: 0.001 for d in DAYS}
    m0 = compute_metrics(r, dict.fromkeys(DAYS, 0.0))
    m1 = compute_metrics(r, dict.fromkeys(DAYS, 0.0004))
    assert m1.mean_excess_ann == pytest.approx(m0.mean_excess_ann - 0.0004 * 252)
    assert m0.sharpe is None  # zero variance: undefined, not infinite
    with pytest.raises(MetricsError, match="never assumed zero"):
        compute_metrics(r, {DAYS[0]: 0.0})


def test_strategy_metrics_gross_and_net() -> None:
    res = suite().results["static"]
    sm = strategy_metrics(res, rf_zero(), RF_ZERO)
    assert sm.risk_free == RF_ZERO and set(sm.net) == {"base", "stressed"}
    assert sm.gross.n_periods == len(res.returns) - 1
    assert sm.net["stressed"].total_return < sm.net["base"].total_return < sm.gross.total_return
    nav = res.nav()
    assert 1 + sm.gross.total_return == pytest.approx(nav[res.end])
    t = sm.trading
    assert t.n_rebalances == len(res.rebalances) and t.mean_turnover_per_rebalance > 0
    assert t.mean_gross_exposure == pytest.approx(1.0, abs=0.02)
    assert t.mean_cash_weight == pytest.approx(0.0, abs=0.02)


def test_risk_free_series_must_match_declaration() -> None:
    res = suite().results["static"]
    tbill = RiskFreeSpec(mode="treasury_bill_proxy", series_id="DTB3")
    with pytest.raises(MetricsError, match="mode"):
        strategy_metrics(res, rf_zero(), tbill)
    cal = market().calendar
    pts = [
        RatePoint(
            observation_date=date(2020, 12, 31),
            annual_rate_pct=2.0,
            available_at=cal.session_close(date(2020, 12, 31)),
            source_id="DTB3",
        )
    ]
    series = risk_free_returns(tbill, cal, res.start, res.end, pts)
    sm = strategy_metrics(res, series, tbill)
    sz = strategy_metrics(res, rf_zero(), RF_ZERO)
    assert sm.gross.sharpe is not None and sz.gross.sharpe is not None
    assert sm.gross.sharpe < sz.gross.sharpe  # positive rate lowers excess return
    assert sm.gross.cagr == sz.gross.cagr  # raw returns unaffected
