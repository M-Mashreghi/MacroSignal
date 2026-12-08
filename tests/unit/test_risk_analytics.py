"""Drawdown, tail risk & exposure analytics (Task 7.2)."""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pytest

from fakes_eval import RF_ZERO, rf_zero, suite
from macrosignal.evaluation.metrics import MetricsError, strategy_metrics
from macrosignal.evaluation.risk import drawdown_episodes, risk_report, tail_risk

D = [date(2026, 1, 1) + timedelta(days=i) for i in range(6)]


def test_drawdown_episodes() -> None:
    r = dict(zip(D, [0.10, -0.10, -0.10, 0.30, -0.05, 0.0], strict=True))
    eps = drawdown_episodes(r)
    assert len(eps) == 2
    a, b = eps
    assert (a.peak, a.trough, a.recovery) == (D[0], D[2], D[3])
    assert a.depth == pytest.approx(0.81 - 1) and a.sessions_to_trough == 2
    assert a.sessions_to_recovery == 1 and a.duration_sessions == 3
    assert b.recovery is None and b.depth == pytest.approx(-0.05)
    # a loss on the very first session counts from the starting value
    first = drawdown_episodes({D[0]: -0.1, D[1]: 0.2})
    assert first[0].peak == D[0] and first[0].sessions_to_trough == 1


def test_tail_risk() -> None:
    rng = np.random.default_rng(1)
    vals = rng.normal(0, 0.01, 1000)
    days = [date(2020, 1, 1) + timedelta(days=i) for i in range(1000)]
    t = tail_risk(dict(zip(days, vals, strict=True)))
    assert t.var["0.95"] == pytest.approx(-np.quantile(vals, 0.05))
    assert t.expected_shortfall["0.99"] > t.var["0.99"] > t.var["0.95"] > 0
    assert t.worst_return == vals.min() and abs(t.skewness) < 0.2
    with pytest.raises(MetricsError):
        tail_risk(dict(zip(days[:5], vals[:5], strict=True)))


def test_report_consistent_with_metrics() -> None:
    res = suite().results["signal_full"]
    rep = risk_report(res)
    m = strategy_metrics(res, rf_zero(), RF_ZERO)
    assert rep.max_drawdown == pytest.approx(m.gross.max_drawdown)
    assert rep.mean_gross == pytest.approx(m.trading.mean_gross_exposure)
    assert rep.mean_cash == pytest.approx(m.trading.mean_cash_weight)
    assert len(rep.exposure) == m.gross.n_periods
    net = risk_report(res, "stressed")
    assert net.max_drawdown <= rep.max_drawdown + 1e-12
    for p in rep.exposure:
        assert 0 <= p.herfindahl <= 1 and p.max_weight < 0.5  # 0.4 cap plus drift
        assert p.gross + p.cash == pytest.approx(1.0)
    rep.model_dump_json()  # serializable for dashboard / report


def test_concentration_of_single_asset() -> None:
    res = suite().results["static"]
    assert risk_report(res).mean_herfindahl == pytest.approx(0.6**2 + 0.4**2, abs=0.02)
