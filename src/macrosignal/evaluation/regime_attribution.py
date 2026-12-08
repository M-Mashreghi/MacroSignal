"""Regime-conditioned performance attribution.

Each holding-period session ``d`` is assigned the **canonical** regime that
was known when the holdings for ``d`` were in place: the latest regime
observation with ``as_of`` at or before the previous session's close (the
close at which the session's holdings were last set).  Raw latent state ids
are never used - observations must be aligned (``dominant_state``).

Confidence per session is the dominant canonical probability (1.0 for hard
labels), multiplied by the alignment confidence when present, and is bucketed
as ``high`` / ``low`` at ``confidence_threshold``.

For every regime (and regime x confidence bucket) the attribution reports
sample size, share of time, mean / annualized return, annualized volatility,
compounded return inside the regime, and the additive contribution to the
total log return.  Live-strategy attribution refuses diagnostic / smoothed
states (:class:`LiveStateError`); passing ``diagnostic=True`` allows them and
labels every output row ``diagnostic`` (ex-post analysis only).
Sessions before the first regime observation are reported as ``unknown``.
"""

from __future__ import annotations

import math
from bisect import bisect_right
from collections.abc import Mapping, Sequence
from datetime import date

import numpy as np
from pydantic import BaseModel, ConfigDict

from macrosignal.backtest.sessions import SessionResolver
from macrosignal.domain.regime import FUTURE_INFORMED, LiveStateError, RegimeObservation

UNKNOWN = "unknown"


class RegimeBucket(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    regime: str
    confidence: str  # "all", "high", "low"
    n_sessions: int
    time_share: float
    mean_return: float
    ann_return: float
    ann_vol: float | None
    compounded_return: float
    log_return_contribution: float
    small_sample: bool


class RegimeAttribution(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    scenario: str
    diagnostic: bool
    confidence_threshold: float
    n_sessions: int
    buckets: tuple[RegimeBucket, ...]
    session_regimes: dict[str, str]


def _confidence(s: RegimeObservation) -> float:
    if s.canonical_probabilities:
        c = max(s.canonical_probabilities.values())
    else:
        c = 1.0
    if s.alignment_confidence is not None:
        c *= s.alignment_confidence
    return c


def regime_attribution(
    returns: Mapping[date, float],
    states: Sequence[RegimeObservation],
    resolver: SessionResolver,
    *,
    scenario: str = "gross",
    diagnostic: bool = False,
    confidence_threshold: float = 0.6,
    min_sessions: int = 20,
    periods_per_year: int = 252,
) -> RegimeAttribution:
    for s in states:
        if not diagnostic and (s.diagnostic or s.probability_type in FUTURE_INFORMED):
            raise LiveStateError(
                f"{s.fit_id} @ {s.as_of.isoformat()}: diagnostic / smoothed state in a live "
                "attribution; pass diagnostic=True for an explicitly labelled ex-post analysis"
            )
        if not s.is_aligned:
            raise LiveStateError(f"{s.fit_id}: unaligned raw state ids cannot be attributed")
    ordered = sorted(states, key=lambda s: s.as_of)
    times = [s.as_of for s in ordered]
    days = sorted(returns)
    labels: dict[date, tuple[str, float]] = {}
    for d in days:
        known_at = resolver.close_time(resolver.previous_session(d))
        i = bisect_right(times, known_at) - 1
        if i < 0:
            labels[d] = (UNKNOWN, 0.0)
        else:
            st = ordered[i]
            labels[d] = (st.dominant_state or UNKNOWN, _confidence(st))
    total_log = sum(math.log1p(returns[d]) for d in days)
    n = len(days)

    def bucket(regime: str, conf: str, sel: list[date]) -> RegimeBucket:
        r = np.array([returns[d] for d in sel])
        k = len(sel)
        return RegimeBucket(
            regime=regime,
            confidence=conf,
            n_sessions=k,
            time_share=k / n if n else 0.0,
            mean_return=float(r.mean()),
            ann_return=float(r.mean() * periods_per_year),
            ann_vol=float(r.std(ddof=1) * math.sqrt(periods_per_year)) if k > 1 else None,
            compounded_return=float(np.prod(1 + r) - 1),
            log_return_contribution=float(np.sum(np.log1p(r))),
            small_sample=k < min_sessions,
        )

    out: list[RegimeBucket] = []
    for regime in sorted({lab for lab, _ in labels.values()}):
        sel = [d for d in days if labels[d][0] == regime]
        out.append(bucket(regime, "all", sel))
        for conf, pred in (
            ("high", lambda c: c >= confidence_threshold),
            ("low", lambda c: c < confidence_threshold),
        ):
            part = [d for d in sel if pred(labels[d][1])]
            if part:
                out.append(bucket(regime, conf, part))
    assert (
        abs(sum(b.log_return_contribution for b in out if b.confidence == "all") - total_log) < 1e-9
    )
    return RegimeAttribution(
        scenario=scenario,
        diagnostic=diagnostic,
        confidence_threshold=confidence_threshold,
        n_sessions=n,
        buckets=tuple(out),
        session_regimes={d.isoformat(): labels[d][0] for d in days},
    )
