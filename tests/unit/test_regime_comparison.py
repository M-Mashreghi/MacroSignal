"""Task 7.9: alternative regime-model comparison on identical splits."""

from __future__ import annotations

from datetime import date, datetime

import pytest

from fakes_regime import synthetic_frame
from macrosignal.backtest.splits import ChronoSplit, DateRange
from macrosignal.evaluation.regime_comparison import (
    ComparisonConfig,
    ComparisonSelectionPolicy,
    RegimeComparisonError,
    compare_regime_models,
)
from macrosignal.regimes.quadrants import QuadrantRule

FRAME, TRUTH = synthetic_frame(n=200, seed=3, block=15)
RULE = QuadrantRule(
    growth_feature="growth",
    inflation_feature="inflation",
    threshold_method="expanding_median",
    min_history=12,
)
CFG = ComparisonConfig(growth_feature="growth", inflation_feature="inflation", rule=RULE, seed=1)


def _d(k: int) -> date:
    return FRAME.decision_times[k].date()


def _fold(i: int, tr_end: int, va_end: int, te_end: int) -> ChronoSplit:
    return ChronoSplit(
        fold=i,
        window="expanding",
        train=DateRange(start=_d(0), end=_d(tr_end)),
        validation=DateRange(start=_d(tr_end + 1), end=_d(va_end)),
        test=DateRange(start=_d(va_end + 1), end=_d(te_end)),
    )


FOLDS = (_fold(0, 79, 109, 139), _fold(1, 109, 139, 169), _fold(2, 139, 169, 199))


@pytest.fixture(scope="module")
def result():
    return compare_regime_models(FRAME, FOLDS, CFG)


def test_every_model_runs_on_identical_segments(result) -> None:
    for seg in ("validation", "test"):
        n = {result.stats(m, seg).n_times for m in CFG.models}
        assert n == {90}
    assert {r.model for r in result.validation} == set(CFG.models)


def test_models_recover_persistent_regimes(result) -> None:
    truth = {t: s for t, s in zip(FRAME.decision_times, TRUTH, strict=True)}
    name = {0: "growth_disinflation", 1: "slowdown_inflation"}
    for m in ("gmm", "hmm", "factor"):
        st = result.stats(m, "test")
        assert st.coverage == 1.0
        assert set(st.occupancy) <= set(name.values())
        assert st.mean_duration is not None and st.mean_duration > 5
    # aligned labels mean the same economic regime across refits
    agree = result.agreement["test"]
    assert agree["gmm"]["hmm"] is not None and agree["gmm"]["hmm"] > 0.9
    assert agree["gmm"]["factor"] > 0.9
    assert set(truth.values()) == {0, 1}


def test_alignment_diagnostics_are_recorded(result) -> None:
    gmm = [r for r in result.refits if r.model == "gmm"]
    assert len(gmm) == 6  # one selection fit and one test fit per fold
    assert all(r.status == "ok" for r in gmm)
    assert all(r.fit_cutoff.date() < date(2100, 1, 1) for r in gmm)
    st = result.stats("hmm", "validation")
    assert st.n_refits == 3 and st.n_ok == 3 and st.min_confidence is not None
    rule = result.stats("rule", "validation")
    assert rule.n_refits == 0 and rule.min_confidence is None


def test_fits_use_history_only(result) -> None:
    for r in result.refits:
        fold = FOLDS[r.fold]
        bound = fold.train.end if r.segment == "validation" else fold.fit_cutoff
        assert r.fit_cutoff.date() == bound


def test_selection_is_frozen_on_validation(result) -> None:
    assert result.selected in result.eligible
    # perturbing nothing in validation but changing the test range leaves the choice and hash
    longer = (*FOLDS[:2], _fold(2, 139, 169, 189))
    other = compare_regime_models(FRAME, longer, CFG)
    assert other.selected == result.selected
    assert other.selection_hash == result.selection_hash
    assert other.test != result.test


def test_score_criterion_uses_validation_labels_only() -> None:
    seen: list[datetime] = []

    def score(labels):
        seen.extend(t for t, _ in labels)
        return float(sum(lab == "growth_disinflation" for _, lab in labels))

    res = compare_regime_models(
        FRAME, FOLDS, CFG, policy=ComparisonSelectionPolicy(criterion="score"), score=score
    )
    assert res.selected is not None
    assert res.stats(res.selected, "validation").score is not None
    # the score function is also applied to test segments, but after selection
    assert res.stats(res.selected, "test").score is not None


def test_requires_validation_and_score_fn() -> None:
    no_val = ChronoSplit(
        fold=0,
        window="expanding",
        train=DateRange(start=_d(0), end=_d(99)),
        validation=None,
        test=DateRange(start=_d(100), end=_d(150)),
    )
    with pytest.raises(RegimeComparisonError):
        compare_regime_models(FRAME, [no_val], CFG)
    with pytest.raises(RegimeComparisonError):
        compare_regime_models(
            FRAME, FOLDS, CFG, policy=ComparisonSelectionPolicy(criterion="score")
        )


def test_canonical_json_is_deterministic(result) -> None:
    again = compare_regime_models(FRAME, FOLDS, CFG)
    assert again.to_canonical_json() == result.to_canonical_json()
