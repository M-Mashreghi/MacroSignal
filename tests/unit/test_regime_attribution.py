"""Regime-conditioned performance attribution (Task 7.3)."""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta

import pytest

from fakes_eval import market, suite
from macrosignal.domain.regime import (
    LiveStateError,
    ProbabilityType,
    RegimeObservation,
    StateKind,
)
from macrosignal.evaluation.metrics import holding_returns
from macrosignal.evaluation.regime_attribution import regime_attribution

RES = suite().results["static"]
RETURNS = {d: RES.gross()[d] for d in holding_returns(RES)}
R = market().resolver


def _hard(t: datetime, label: str) -> RegimeObservation:
    return RegimeObservation(
        as_of=t,
        fit_id="quadrants_v1",
        model_version="1",
        fit_cutoff=t,
        probability_type=ProbabilityType.HARD_RULE,
        kind=StateKind.HARD_LABEL,
        canonical_state_id=label,
    )


def _prob(t: datetime, p_exp: float, smoothed: bool = False) -> RegimeObservation:
    return RegimeObservation(
        as_of=t,
        fit_id="hmm_k2",
        model_version="1",
        fit_cutoff=t - timedelta(days=30),
        probability_type=ProbabilityType.SMOOTHED if smoothed else ProbabilityType.FILTERED,
        kind=StateKind.PROBABILITY_VECTOR,
        raw_probabilities={0: p_exp, 1: 1 - p_exp},
        canonical_probabilities={"expansion": p_exp, "slowdown": 1 - p_exp},
        alignment_confidence=0.9,
        diagnostic=smoothed,
    )


# Monthly hard labels, alternating each quarter.
MONTHS = sorted({(d.year, d.month) for d in RETURNS})
HARD = [
    _hard(
        R.close_time(R.session_on_or_after(date(y, m, 1))),
        "expansion" if (m - 1) // 3 % 2 == 0 else "slowdown",
    )
    for y, m in MONTHS[1:]  # first month has no label yet: reported as unknown
]


def test_attribution_by_regime() -> None:
    att = regime_attribution(RETURNS, HARD, R)
    alls = {b.regime: b for b in att.buckets if b.confidence == "all"}
    assert set(alls) == {"expansion", "slowdown", "unknown"}
    assert sum(b.n_sessions for b in alls.values()) == att.n_sessions == len(RETURNS)
    assert sum(b.time_share for b in alls.values()) == pytest.approx(1.0)
    total = sum(math.log1p(r) for r in RETURNS.values())
    assert sum(b.log_return_contribution for b in alls.values()) == pytest.approx(total)
    assert alls["unknown"].small_sample  # only sessions before the first label


def test_regime_is_the_one_known_before_the_session() -> None:
    att = regime_attribution(RETURNS, HARD, R)
    first_label_day = HARD[1].as_of.date()  # label published at this session's close
    nxt = R.next_session(first_label_day)
    assert att.session_regimes[first_label_day.isoformat()] == HARD[0].canonical_state_id
    assert att.session_regimes[nxt.isoformat()] == HARD[1].canonical_state_id


def test_confidence_buckets() -> None:
    states = [_prob(s.as_of, 0.95 if i % 2 else 0.55) for i, s in enumerate(HARD)]
    att = regime_attribution(RETURNS, states, R, confidence_threshold=0.6)
    conf = {(b.regime, b.confidence) for b in att.buckets}
    assert ("expansion", "high") in conf and ("expansion", "low") in conf
    for regime in ("expansion",):  # dominant state is always expansion here
        parts = [b for b in att.buckets if b.regime == regime and b.confidence != "all"]
        whole = next(b for b in att.buckets if b.regime == regime and b.confidence == "all")
        assert sum(p.n_sessions for p in parts) == whole.n_sessions


def test_smoothed_states_only_as_labelled_diagnostic() -> None:
    smoothed = [_prob(s.as_of, 0.8, smoothed=True) for s in HARD]
    with pytest.raises(LiveStateError, match="diagnostic=True"):
        regime_attribution(RETURNS, smoothed, R)
    att = regime_attribution(RETURNS, smoothed, R, diagnostic=True)
    assert att.diagnostic


def test_unaligned_states_rejected() -> None:
    t = HARD[0].as_of
    raw = RegimeObservation(
        as_of=t,
        fit_id="gmm",
        model_version="1",
        fit_cutoff=t,
        probability_type=ProbabilityType.MIXTURE_POSTERIOR,
        kind=StateKind.PROBABILITY_VECTOR,
        raw_probabilities={0: 0.5, 1: 0.5},
    )
    with pytest.raises(LiveStateError, match="unaligned"):
        regime_attribution(RETURNS, [raw], R)
