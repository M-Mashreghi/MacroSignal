"""Dependence-aware inference for strategy and event comparisons.

Daily strategy returns (and overlapping event windows) are serially
dependent and heteroskedastic, so i.i.d. formulas understate uncertainty.

* :func:`block_bootstrap_ci` - circular moving-block bootstrap percentile
  confidence interval of any statistic (fixed seed, explicit block length;
  default ``ceil(n ** (1/3))``).
* :func:`compare_returns` - paired comparison of two aligned return series
  (strategy vs benchmark): difference in annualized mean and in Sharpe with
  block-bootstrap CIs and a two-sided bootstrap p-value; both series are
  resampled with the *same* blocks to keep their cross-dependence.
* :func:`newey_west_mean` - HAC (Bartlett kernel) standard error and t-stat
  of a mean, lag default ``floor(4 (n/100)^(2/9))``.
* :func:`hac_regression` - OLS with Newey-West covariance (statsmodels), e.g.
  strategy excess returns on benchmark or surprise regressors.

Every result reports the sample count, method and assumptions in plain text.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from datetime import date

import numpy as np
from pydantic import BaseModel, ConfigDict


class InferenceError(ValueError):
    """Not enough data or inconsistent inputs for inference."""


def default_block_length(n: int) -> int:
    return max(1, math.ceil(n ** (1 / 3)))


def default_hac_lags(n: int) -> int:
    return int(math.floor(4 * (n / 100) ** (2 / 9)))


def _block_indices(n: int, block: int, rng: np.random.Generator) -> np.ndarray:
    starts = rng.integers(0, n, size=math.ceil(n / block))
    idx = (starts[:, None] + np.arange(block)[None, :]) % n
    return idx.ravel()[:n]


class BootstrapCI(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    estimate: float
    lower: float
    upper: float
    level: float
    n: int
    block_length: int
    n_boot: int
    seed: int
    method: str = "circular moving-block bootstrap, percentile interval"


def block_bootstrap_ci(
    x: Sequence[float] | np.ndarray,
    stat: Callable[[np.ndarray], float],
    *,
    block_length: int | None = None,
    n_boot: int = 2000,
    level: float = 0.95,
    seed: int = 0,
) -> BootstrapCI:
    arr = np.asarray(x, dtype=float)
    n = len(arr)
    if n < 10:
        raise InferenceError("block bootstrap needs at least 10 observations")
    b = block_length or default_block_length(n)
    rng = np.random.default_rng(seed)
    draws = np.array([stat(arr[_block_indices(n, b, rng)]) for _ in range(n_boot)])
    a = (1 - level) / 2
    return BootstrapCI(
        estimate=float(stat(arr)),
        lower=float(np.quantile(draws, a)),
        upper=float(np.quantile(draws, 1 - a)),
        level=level,
        n=n,
        block_length=b,
        n_boot=n_boot,
        seed=seed,
    )


def _sharpe(x: np.ndarray, ppy: int) -> float:
    sd = x.std(ddof=1)
    return float(x.mean() / sd * math.sqrt(ppy)) if sd > 0 else 0.0


class ComparisonResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    n: int
    block_length: int
    n_boot: int
    seed: int
    level: float
    mean_diff_ann: float
    mean_diff_ci: tuple[float, float]
    mean_diff_p_value: float
    sharpe_a: float
    sharpe_b: float
    sharpe_diff: float
    sharpe_diff_ci: tuple[float, float]
    sharpe_diff_p_value: float
    assumptions: str


def compare_returns(
    a: Mapping[date, float],
    b: Mapping[date, float],
    *,
    block_length: int | None = None,
    n_boot: int = 2000,
    level: float = 0.95,
    seed: int = 0,
    periods_per_year: int = 252,
) -> ComparisonResult:
    if set(a) != set(b):
        raise InferenceError("series must cover the same sessions (paired comparison)")
    days = sorted(a)
    x = np.array([a[d] for d in days])
    y = np.array([b[d] for d in days])
    n = len(days)
    if n < 30:
        raise InferenceError("need at least 30 paired observations")
    bl = block_length or default_block_length(n)
    rng = np.random.default_rng(seed)
    md, sd = [], []
    for _ in range(n_boot):
        i = _block_indices(n, bl, rng)
        md.append((x[i] - y[i]).mean() * periods_per_year)
        sd.append(_sharpe(x[i], periods_per_year) - _sharpe(y[i], periods_per_year))
    md_a, sd_a = np.array(md), np.array(sd)
    q = (1 - level) / 2
    est_md = float((x - y).mean() * periods_per_year)
    est_sd = _sharpe(x, periods_per_year) - _sharpe(y, periods_per_year)

    def p_value(draws: np.ndarray, est: float) -> float:
        # two-sided: how often the centred bootstrap distribution is as extreme as est
        centred = draws - draws.mean()
        return float(np.mean(np.abs(centred) >= abs(est)))

    return ComparisonResult(
        n=n,
        block_length=bl,
        n_boot=n_boot,
        seed=seed,
        level=level,
        mean_diff_ann=est_md,
        mean_diff_ci=(float(np.quantile(md_a, q)), float(np.quantile(md_a, 1 - q))),
        mean_diff_p_value=p_value(md_a, est_md),
        sharpe_a=_sharpe(x, periods_per_year),
        sharpe_b=_sharpe(y, periods_per_year),
        sharpe_diff=est_sd,
        sharpe_diff_ci=(float(np.quantile(sd_a, q)), float(np.quantile(sd_a, 1 - q))),
        sharpe_diff_p_value=p_value(sd_a, est_sd),
        assumptions=(
            f"Paired circular moving-block bootstrap (block length {bl}, {n_boot} draws, "
            f"seed {seed}) resampling both series with the same blocks; assumes stationarity "
            "and dependence shorter than the block length. Not adjusted for multiple testing "
            "or strategy search (see the selection-bias disclosure)."
        ),
    )


class HacMean(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    n: int
    lags: int
    mean: float
    se: float
    t_stat: float | None
    assumptions: str


def newey_west_mean(x: Sequence[float] | np.ndarray, lags: int | None = None) -> HacMean:
    arr = np.asarray(x, dtype=float)
    n = len(arr)
    if n < 10:
        raise InferenceError("need at least 10 observations")
    L = default_hac_lags(n) if lags is None else lags
    e = arr - arr.mean()
    s = float(e @ e) / n
    for k in range(1, L + 1):
        w = 1 - k / (L + 1)
        s += 2 * w * float(e[k:] @ e[:-k]) / n
    se = math.sqrt(max(s, 0.0) / n)
    return HacMean(
        n=n,
        lags=L,
        mean=float(arr.mean()),
        se=se,
        t_stat=float(arr.mean() / se) if se > 0 else None,
        assumptions=(
            f"Newey-West HAC (Bartlett kernel, {L} lags); large-sample normal approximation."
        ),
    )


class HacRegression(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    n: int
    lags: int
    params: dict[str, float]
    se: dict[str, float]
    t_stats: dict[str, float]
    p_values: dict[str, float]
    r_squared: float
    assumptions: str


def hac_regression(
    y: Sequence[float], x: Mapping[str, Sequence[float]], lags: int | None = None
) -> HacRegression:
    import statsmodels.api as sm  # type: ignore[import-untyped]

    yy = np.asarray(y, dtype=float)
    n = len(yy)
    if any(len(v) != n for v in x.values()):
        raise InferenceError("regressors must have the same length as y")
    if n < 30:
        raise InferenceError("need at least 30 observations")
    names = ["const", *x]
    design = np.column_stack([np.ones(n), *[np.asarray(v, dtype=float) for v in x.values()]])
    L = default_hac_lags(n) if lags is None else lags
    fit = sm.OLS(yy, design).fit(cov_type="HAC", cov_kwds={"maxlags": L})
    return HacRegression(
        n=n,
        lags=L,
        params=dict(zip(names, map(float, fit.params), strict=True)),
        se=dict(zip(names, map(float, fit.bse), strict=True)),
        t_stats=dict(zip(names, map(float, fit.tvalues), strict=True)),
        p_values=dict(zip(names, map(float, fit.pvalues), strict=True)),
        r_squared=float(fit.rsquared),
        assumptions=f"OLS with Newey-West HAC covariance ({L} lags).",
    )
