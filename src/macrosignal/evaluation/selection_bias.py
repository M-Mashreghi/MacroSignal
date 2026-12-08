"""Selection-bias disclosure and deflated-performance diagnostics (task 7.11).

Two parts:

* :func:`selection_disclosure` turns a :class:`~macrosignal.evaluation.search_registry.
  SearchRegistry` into a plain-language disclosure: how many variants were tried, across which
  dimensions, which metric chose the winner, whether the test segment was untouched, and whether the
  search was reopened after test results were seen.  :func:`headline_sharpe` is the only helper that
  formats a "best Sharpe" sentence, and it always embeds that search context.

* Optional statistics (Bailey & Lopez de Prado):

  - :func:`probabilistic_sharpe_ratio` - probability that the true per-period Sharpe exceeds a
    benchmark, given sample length, skewness and kurtosis;
  - :func:`expected_max_sharpe` - expected maximum Sharpe of ``n_trials`` independent zero-skill
    trials with the observed cross-trial Sharpe variance;
  - :func:`deflated_sharpe_ratio` - PSR evaluated against that expected maximum.

  Assumptions (stored on every :class:`DeflatedSharpe`): returns are treated as stationary and
  serially independent; ``n_trials`` is the number of *effectively independent* trials (the raw
  registry count is an upper bound when variants are correlated); Sharpe ratios are per-period
  (not annualized) inside the formulas.  Samples shorter than ``min_observations`` are refused.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

import numpy as np
from pydantic import BaseModel, ConfigDict, Field
from scipy.stats import kurtosis, norm, skew  # type: ignore[import-untyped]

from macrosignal.evaluation.search_registry import SearchRegistry, SearchSummary

EULER_GAMMA = 0.5772156649015329
DSR_ASSUMPTIONS = (
    "returns treated as stationary and serially independent",
    "n_trials counts effectively independent trials; correlated variants overstate it",
    "Sharpe ratios are per-period inside the formulas, annualized only for display",
    "non-normality enters through sample skewness and (non-excess) kurtosis",
)


class SelectionBiasError(ValueError):
    pass


class DeflatedSharpe(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    n_observations: int
    periods_per_year: int
    sharpe_per_period: float
    sharpe_annualized: float
    skewness: float
    kurtosis: float
    benchmark_sharpe_per_period: float
    psr: float
    n_trials: int | None = None
    trial_sharpe_variance: float | None = None
    expected_max_sharpe_per_period: float | None = None
    dsr: float | None = None
    assumptions: tuple[str, ...] = DSR_ASSUMPTIONS


class SelectionDisclosure(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    summary: SearchSummary
    lines: tuple[str, ...]
    warnings: tuple[str, ...] = Field(default_factory=tuple)
    deflated: DeflatedSharpe | None = None

    @property
    def text(self) -> str:
        return "\n".join((*self.lines, *(f"WARNING: {w}" for w in self.warnings)))


def _clean(returns: Sequence[float] | np.ndarray, min_observations: int) -> np.ndarray:
    r = np.asarray(returns, dtype=float)
    r = r[np.isfinite(r)]
    if r.size < min_observations:
        raise SelectionBiasError(
            f"{r.size} observations < min_observations={min_observations}; diagnostic withheld"
        )
    if float(np.std(r, ddof=1)) == 0.0:
        raise SelectionBiasError("zero return variance")
    return r


def probabilistic_sharpe_ratio(
    returns: Sequence[float] | np.ndarray,
    *,
    benchmark_sharpe: float = 0.0,
    periods_per_year: int = 252,
    min_observations: int = 60,
) -> DeflatedSharpe:
    """PSR of excess returns against a per-period benchmark Sharpe."""
    r = _clean(returns, min_observations)
    n = r.size
    sr = float(np.mean(r) / np.std(r, ddof=1))
    g3 = float(skew(r, bias=False))
    g4 = float(kurtosis(r, fisher=False, bias=False))
    denom = 1.0 - g3 * sr + (g4 - 1.0) / 4.0 * sr * sr
    if denom <= 0:
        raise SelectionBiasError("non-positive PSR variance term; moments are degenerate")
    z = (sr - benchmark_sharpe) * math.sqrt(n - 1) / math.sqrt(denom)
    return DeflatedSharpe(
        n_observations=n,
        periods_per_year=periods_per_year,
        sharpe_per_period=sr,
        sharpe_annualized=sr * math.sqrt(periods_per_year),
        skewness=g3,
        kurtosis=g4,
        benchmark_sharpe_per_period=benchmark_sharpe,
        psr=float(norm.cdf(z)),
    )


def expected_max_sharpe(n_trials: int, trial_sharpe_variance: float) -> float:
    """Expected maximum per-period Sharpe of ``n_trials`` independent zero-skill trials."""
    if n_trials < 1:
        raise SelectionBiasError("n_trials must be >= 1")
    if trial_sharpe_variance < 0:
        raise SelectionBiasError("trial Sharpe variance must be non-negative")
    if n_trials == 1:
        return 0.0
    a = norm.ppf(1.0 - 1.0 / n_trials)
    b = norm.ppf(1.0 - 1.0 / (n_trials * math.e))
    return float(math.sqrt(trial_sharpe_variance) * ((1 - EULER_GAMMA) * a + EULER_GAMMA * b))


def deflated_sharpe_ratio(
    returns: Sequence[float] | np.ndarray,
    *,
    n_trials: int,
    trial_sharpes: Sequence[float] | None = None,
    trial_sharpe_variance: float | None = None,
    periods_per_year: int = 252,
    min_observations: int = 60,
) -> DeflatedSharpe:
    """DSR: PSR against the expected maximum Sharpe of the search.

    Pass either the per-period Sharpe ratios of all trials (their variance is used) or the
    variance directly.
    """
    if (trial_sharpes is None) == (trial_sharpe_variance is None):
        raise SelectionBiasError("give exactly one of trial_sharpes or trial_sharpe_variance")
    if trial_sharpes is not None:
        ts = np.asarray(trial_sharpes, dtype=float)
        if ts.size < 2:
            raise SelectionBiasError("need at least two trial Sharpe ratios for their variance")
        trial_sharpe_variance = float(np.var(ts, ddof=1))
    assert trial_sharpe_variance is not None
    sr0 = expected_max_sharpe(n_trials, trial_sharpe_variance)
    psr = probabilistic_sharpe_ratio(
        returns,
        benchmark_sharpe=sr0,
        periods_per_year=periods_per_year,
        min_observations=min_observations,
    )
    return psr.model_copy(
        update={
            "n_trials": n_trials,
            "trial_sharpe_variance": trial_sharpe_variance,
            "expected_max_sharpe_per_period": sr0,
            "dsr": psr.psr,
        }
    )


def _dimension_phrase(summary: SearchSummary) -> str:
    if not summary.dimensions:
        return "no tagged search dimensions"
    parts = []
    for key, values in summary.dimensions.items():
        dim, name = key.split(":", 1)
        parts.append(f"{name} ({dim}, {len(values)} value{'s' if len(values) != 1 else ''})")
    return ", ".join(parts)


def selection_disclosure(
    registry: SearchRegistry, *, deflated: DeflatedSharpe | None = None
) -> SelectionDisclosure:
    """Plain-language disclosure of search breadth and selection bias."""
    s = registry.summary()
    fam = ", ".join(f"{k} ({v})" for k, v in s.families.items()) or "none"
    lines = [
        f"Search registry {s.registry_id}: {s.n_variants} variant(s) were registered "
        f"across families {fam}.",
        f"Parameters varied: {_dimension_phrase(s)}.",
        f"{s.n_with_validation} variant(s) have a validation result for the selection metric "
        f"'{s.selection_metric}' ({registry.direction}imised on validation data only).",
    ]
    warnings: list[str] = []
    if s.selected is None:
        lines.append("No variant has been selected yet; no performance should be presented.")
    else:
        sel = registry.selection
        assert sel is not None
        lines.append(
            f"Selected variant {s.selected} was frozen at {sel.frozen_at.isoformat()} out of "
            f"{sel.n_candidates} candidate(s): {sel.rationale}."
        )
    if s.n_test_evaluations == 0:
        lines.append("The test segment has not been evaluated.")
    else:
        lines.append(
            f"The test segment was evaluated {s.n_test_evaluations} time(s), only after the "
            "selection was frozen."
        )
    if s.test_contaminated:
        warnings.append(
            f"the search was reopened {s.n_reopen} time(s) after test results were seen; test "
            "performance is not an out-of-sample estimate"
        )
    if s.n_variants > 1:
        lines.append(
            "The best result of a search is biased upward: with many variants some look good by "
            "chance. Read the selected variant's performance together with the number tried."
        )
    if deflated is not None:
        lines.append(
            f"Probabilistic Sharpe ratio vs benchmark {deflated.benchmark_sharpe_per_period:.4f} "
            f"per period: {deflated.psr:.3f}."
        )
        if deflated.dsr is not None:
            lines.append(
                f"Deflated Sharpe ratio for {deflated.n_trials} trial(s) (expected max Sharpe "
                f"{deflated.expected_max_sharpe_per_period:.4f} per period): {deflated.dsr:.3f}. "
                "Assumptions: " + "; ".join(deflated.assumptions) + "."
            )
            if deflated.n_trials is not None and deflated.n_trials > s.n_variants:
                warnings.append("DSR n_trials exceeds the number of registered variants")
            if deflated.n_trials is not None and deflated.n_trials < s.n_variants:
                lines.append(
                    f"n_trials ({deflated.n_trials}) is below the {s.n_variants} registered "
                    "variants; it is an effective-independent-trial estimate and must be justified."
                )
    if deflated is not None and deflated.n_observations < 252:
        warnings.append(f"short sample ({deflated.n_observations} observations)")
    return SelectionDisclosure(
        summary=s, lines=tuple(lines), warnings=tuple(warnings), deflated=deflated
    )


def headline_sharpe(sharpe_annualized: float, disclosure: SelectionDisclosure) -> str:
    """The only sanctioned 'best Sharpe' sentence: always carries the search context."""
    s = disclosure.summary
    if s.selected is None:
        raise SelectionBiasError("no frozen selection; refusing to headline a best Sharpe")
    parts: list[Any] = [
        f"Sharpe {sharpe_annualized:.2f} (annualized) for the variant selected out of "
        f"{s.n_variants} registered variant(s) on validation '{s.selection_metric}'"
    ]
    if disclosure.deflated is not None and disclosure.deflated.dsr is not None:
        parts.append(f"deflated Sharpe probability {disclosure.deflated.dsr:.2f}")
    if s.test_contaminated:
        parts.append("search reopened after test results (not out-of-sample)")
    return "; ".join(parts) + "."
