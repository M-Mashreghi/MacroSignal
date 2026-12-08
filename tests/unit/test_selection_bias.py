"""Task 7.11: selection-bias disclosure and deflated Sharpe diagnostics."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from macrosignal.evaluation.search_registry import SearchRegistry
from macrosignal.evaluation.selection_bias import (
    SelectionBiasError,
    deflated_sharpe_ratio,
    expected_max_sharpe,
    headline_sharpe,
    probabilistic_sharpe_ratio,
    selection_disclosure,
)

T0 = datetime(2026, 1, 1, tzinfo=UTC)
RNG = np.random.default_rng(42)
RETURNS = RNG.normal(0.0005, 0.01, 1000)


def _registry(n: int = 20) -> SearchRegistry:
    reg = SearchRegistry("s-7-11", selection_metric="sharpe", created_at=T0)
    for i in range(n):
        vid = reg.register(
            "signal",
            {"horizon": 5 * (i + 1), "decay": 0.9},
            {"horizon": "horizon", "decay": "decay"},
            registered_at=T0,
        )
        reg.record(vid, "validation", float(i) / n, recorded_at=T0)
    reg.freeze_selection(frozen_at=T0 + timedelta(hours=1))
    return reg


def test_psr_matches_normal_closed_form() -> None:
    r = RNG.normal(0, 1, 5000)
    out = probabilistic_sharpe_ratio(r)
    sr = r.mean() / r.std(ddof=1)
    denom = 1 - out.skewness * sr + (out.kurtosis - 1) / 4 * sr**2
    expected = 0.5 * (1 + math.erf(sr * math.sqrt(len(r) - 1) / math.sqrt(denom) / math.sqrt(2)))
    assert out.psr == pytest.approx(expected)
    assert out.kurtosis == pytest.approx(3.0, abs=0.2)


def test_expected_max_sharpe_grows_with_trials() -> None:
    assert expected_max_sharpe(1, 0.01) == 0.0
    vals = [expected_max_sharpe(n, 0.01) for n in (2, 10, 100, 1000)]
    assert vals == sorted(vals) and vals[0] > 0
    # roughly sqrt(2 ln N) * sigma for large N
    assert vals[-1] == pytest.approx(0.1 * math.sqrt(2 * math.log(1000)), rel=0.15)


def test_dsr_penalizes_search() -> None:
    one = probabilistic_sharpe_ratio(RETURNS)
    many = deflated_sharpe_ratio(RETURNS, n_trials=100, trial_sharpe_variance=0.0004)
    assert many.dsr is not None and many.dsr < one.psr
    assert many.expected_max_sharpe_per_period > 0
    assert many.assumptions
    via_list = deflated_sharpe_ratio(RETURNS, n_trials=3, trial_sharpes=[0.01, 0.03, 0.05])
    assert via_list.trial_sharpe_variance == pytest.approx(np.var([0.01, 0.03, 0.05], ddof=1))


def test_short_or_bad_inputs_are_refused() -> None:
    with pytest.raises(SelectionBiasError):
        probabilistic_sharpe_ratio(RETURNS[:30])
    with pytest.raises(SelectionBiasError):
        deflated_sharpe_ratio(RETURNS, n_trials=5)
    with pytest.raises(SelectionBiasError):
        probabilistic_sharpe_ratio(np.zeros(100))


def test_disclosure_states_search_breadth() -> None:
    reg = _registry()
    d = selection_disclosure(reg)
    text = d.text
    assert "20 variant(s)" in text
    assert "horizon (horizon, 20 values)" in text
    assert "validation data only" in text
    assert "not been evaluated" in text
    assert not d.warnings


def test_disclosure_flags_contaminated_search() -> None:
    reg = _registry(3)
    sel = reg.selection
    assert sel is not None
    reg.record_test(sel.variant_id, 0.1, recorded_at=T0 + timedelta(hours=2))
    reg.reopen("peeked", at=T0 + timedelta(hours=3))
    d = selection_disclosure(reg)
    assert any("not an out-of-sample" in w for w in d.warnings)
    assert "not out-of-sample" in headline_sharpe(1.2, d)


def test_headline_always_has_context() -> None:
    reg = _registry(20)
    dsr = deflated_sharpe_ratio(RETURNS, n_trials=20, trial_sharpe_variance=0.0004)
    d = selection_disclosure(reg, deflated=dsr)
    h = headline_sharpe(dsr.sharpe_annualized, d)
    assert "out of 20 registered variant(s)" in h and "deflated Sharpe probability" in h
    empty = SearchRegistry("e", selection_metric="sharpe", created_at=T0)
    with pytest.raises(SelectionBiasError):
        headline_sharpe(2.0, selection_disclosure(empty))
