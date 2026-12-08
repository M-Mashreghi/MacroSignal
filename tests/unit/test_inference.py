"""Dependence-aware inference (Task 7.5)."""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pytest

from fakes_eval import suite
from macrosignal.evaluation.inference import (
    InferenceError,
    block_bootstrap_ci,
    compare_returns,
    default_block_length,
    hac_regression,
    newey_west_mean,
)
from macrosignal.evaluation.metrics import holding_returns

RNG = np.random.default_rng(3)


def _ar1(n: int, phi: float) -> np.ndarray:
    e = RNG.normal(0, 1, n)
    x = np.zeros(n)
    for i in range(1, n):
        x[i] = phi * x[i - 1] + e[i]
    return x


def test_block_bootstrap_is_deterministic_and_wider_under_dependence() -> None:
    x = _ar1(1000, 0.8)
    a = block_bootstrap_ci(x, np.mean, seed=1)
    assert a == block_bootstrap_ci(x, np.mean, seed=1)
    assert a.block_length == default_block_length(1000) == 10
    assert a.lower < a.estimate < a.upper
    iid = block_bootstrap_ci(x, np.mean, block_length=1, seed=1)
    long = block_bootstrap_ci(x, np.mean, block_length=50, seed=1)
    assert (long.upper - long.lower) > (iid.upper - iid.lower)
    with pytest.raises(InferenceError):
        block_bootstrap_ci(x[:5], np.mean)


def test_newey_west_matches_statsmodels() -> None:
    x = _ar1(500, 0.5)
    nw = newey_west_mean(x, lags=5)
    reg = hac_regression(x, {}, lags=5)
    assert nw.se == pytest.approx(reg.se["const"], rel=1e-6)
    assert nw.mean == pytest.approx(reg.params["const"])
    assert nw.se > x.std(ddof=0) / np.sqrt(len(x))  # positive autocorrelation widens SE


def test_hac_regression_recovers_beta() -> None:
    n = 400
    b = RNG.normal(0, 0.01, n)
    y = 0.0002 + 0.8 * b + RNG.normal(0, 0.002, n)
    reg = hac_regression(y, {"benchmark": b})
    assert reg.params["benchmark"] == pytest.approx(0.8, abs=0.05)
    assert reg.p_values["benchmark"] < 1e-6 and reg.n == n and reg.lags >= 1
    with pytest.raises(InferenceError):
        hac_regression(y, {"b": b[:-1]})


def test_strategy_comparison() -> None:
    res = suite().results
    days = holding_returns(res["signal_full"])
    a = {d: res["signal_full"].net("base")[d] for d in days}
    b = {d: res["static"].net("base")[d] for d in days}
    cmp = compare_returns(a, b, n_boot=500, seed=2)
    assert cmp.n == len(days) and cmp.block_length == default_block_length(len(days))
    assert cmp.mean_diff_ci[0] < cmp.mean_diff_ci[1]
    assert 0 <= cmp.mean_diff_p_value <= 1 and 0 <= cmp.sharpe_diff_p_value <= 1
    assert "block bootstrap" in cmp.assumptions and "multiple testing" in cmp.assumptions
    same = compare_returns(a, a, n_boot=200)
    assert same.mean_diff_ann == 0 and same.sharpe_diff == 0
    with pytest.raises(InferenceError, match="same sessions"):
        compare_returns(a, {d: v for d, v in b.items() if d != days[0]})
    short = {date(2020, 1, 1) + timedelta(days=i): 0.0 for i in range(10)}
    with pytest.raises(InferenceError):
        compare_returns(short, short)
