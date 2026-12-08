"""Alternative regime-model comparison on identical chronological splits (task 7.9).

Four model families are compared on the *same* :class:`~macrosignal.backtest.splits.ChronoSplit`
folds:

* ``rule`` - growth/inflation quadrant rule (:mod:`macrosignal.regimes.quadrants`); thresholds
  use only earlier decision times, so no fit is needed and labels are canonical by construction;
* ``gmm`` - Gaussian mixture posterior (argmax), aligned to canonical quadrant identities;
* ``hmm`` - HMM **filtered** probabilities (argmax), aligned the same way; smoothed
  probabilities are never used;
* ``factor`` - macro PCA factor state: the standardized feature vector is reconstructed from the
  first ``k`` training-window principal components and classified by quadrant at zero.  The
  reconstruction is invariant to component sign flips, so no state-identity alignment is needed.

For every fold each model is fitted twice, both times on history only:

* a **selection fit** with cutoff at the end of the training range, labelling the validation
  range;
* a **test fit** with cutoff at :attr:`ChronoSplit.fit_cutoff` (end of validation), labelling the
  test range.

GMM / HMM fits are aligned in chronological order: the first fit bootstraps a
:class:`~macrosignal.regimes.alignment.CanonicalStateSet` from its standardized means; every later
fit is aligned to the rolled-forward canonical set.  A fit whose alignment is not ``ok`` contributes
no labels (counted as ``excluded_alignment``) and leaves the canonical set unchanged.

Diagnostics per model and segment: label coverage, occupancy, number of spells, mean spell
duration, switch rate and refit alignment statistics (ok / ambiguous / state-count-changed, minimum
and mean mapping confidence).  Pairwise label agreement is reported for both segments.

Model selection uses **validation-segment statistics only** (an optional ``score`` callable and the
stability rules in :class:`ComparisonSelectionPolicy`).  The selected model and a hash of the
validation table are frozen *before* test statistics are computed; test results are reported for
every model and never feed back into the choice.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Callable, Sequence
from datetime import date, datetime, time
from typing import Any, Literal
from zoneinfo import ZoneInfo

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from macrosignal.backtest.splits import ChronoSplit, DateRange
from macrosignal.domain.manifest import canonical_json
from macrosignal.domain.regime import RegimeObservation
from macrosignal.features.frame import AsOfFeatureFrame
from macrosignal.regimes.alignment import (
    AlignmentResult,
    AlignmentStatus,
    CanonicalStateSet,
    align_states,
    bootstrap_canonical,
    roll_forward,
)
from macrosignal.regimes.gmm import GmmConfig, GmmFit, fit_gmm
from macrosignal.regimes.hmm import HmmConfig, HmmFit, fit_hmm
from macrosignal.regimes.macro_pca import fit_macro_pca
from macrosignal.regimes.quadrants import QuadrantRule, QuadrantStatus, classify, classify_frame

NY = ZoneInfo("America/New_York")
COMPARISON_VERSION = "1"

ModelName = Literal["rule", "gmm", "hmm", "factor"]
Segment = Literal["validation", "test"]
#: ``score(labels)`` where labels are ``(decision_time, canonical_label)`` pairs of one segment.
ScoreFn = Callable[[Sequence[tuple[datetime, str]]], float]


class RegimeComparisonError(ValueError):
    pass


class ComparisonConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    growth_feature: str
    inflation_feature: str
    n_states: int = Field(default=2, ge=2)
    seed: int = 0
    rule: QuadrantRule
    factor_components: int = Field(default=1, ge=1)
    min_alignment_confidence: float = Field(default=0.3, ge=0, le=1)
    models: tuple[ModelName, ...] = ("rule", "gmm", "hmm", "factor")

    @property
    def features(self) -> tuple[str, str]:
        return (self.growth_feature, self.inflation_feature)


class ComparisonSelectionPolicy(BaseModel):
    """Validation-only selection: eligibility rules, then highest score (or mean duration)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    min_coverage: float = Field(default=0.8, ge=0, le=1)
    min_mean_duration: float = Field(default=2.0, ge=0)
    max_ambiguous_refits: int = Field(default=0, ge=0)
    criterion: Literal["score", "mean_duration"] = "mean_duration"


class SegmentStats(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    model: ModelName
    segment: Segment
    n_times: int
    n_labeled: int
    coverage: float
    occupancy: dict[str, float]
    n_spells: int
    mean_duration: float | None
    switch_rate: float | None
    n_refits: int
    n_ok: int
    n_ambiguous: int
    n_state_count_changed: int
    excluded_alignment: int
    min_confidence: float | None
    mean_confidence: float | None
    score: float | None


class RefitRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    model: ModelName
    fold: int
    segment: Segment
    fit_id: str
    fit_cutoff: datetime
    status: str
    min_confidence: float | None
    mapping: dict[int, str]


class RegimeComparison(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: str = COMPARISON_VERSION
    config: ComparisonConfig
    policy: ComparisonSelectionPolicy
    folds: tuple[ChronoSplit, ...]
    validation: tuple[SegmentStats, ...]
    test: tuple[SegmentStats, ...]
    agreement: dict[str, dict[str, dict[str, float | None]]]
    refits: tuple[RefitRecord, ...]
    eligible: tuple[ModelName, ...]
    selected: ModelName | None
    selection_hash: str
    selection_note: str

    def stats(self, model: ModelName, segment: Segment) -> SegmentStats:
        rows = self.validation if segment == "validation" else self.test
        for r in rows:
            if r.model == model:
                return r
        raise KeyError(model)

    def to_canonical_json(self) -> str:
        return canonical_json(self.model_dump(mode="json"))


def _close(d: date) -> datetime:
    return datetime.combine(d, time(23, 59, 59), NY)


def _in(t: datetime, rng: DateRange) -> bool:
    return rng.contains(t.astimezone(NY).date())


def _values(frame: AsOfFeatureFrame, t: datetime, feats: Sequence[str]) -> list[float] | None:
    row = frame.row(t)
    vals: list[float] = []
    for f in feats:
        c = row.get(f)
        if c is None or c.value is None or c.stale:
            return None
        vals.append(float(c.value))
    return vals


def _argmax(probs: dict[str, float] | None) -> str | None:
    if not probs:
        return None
    return max(sorted(probs), key=lambda k: probs[k])


class _Aligner:
    """Chronological canonical alignment shared by every GMM / HMM fit of one model."""

    def __init__(self, cfg: ComparisonConfig) -> None:
        self.cfg = cfg
        self.canonical: CanonicalStateSet | None = None

    def align(self, fit: GmmFit | HmmFit) -> AlignmentResult:
        if self.canonical is None:
            self.canonical = bootstrap_canonical(
                fit.fit_id,
                self.cfg.features,
                fit.means_original,
                fit.means_std,
                fit.scaler.scales,
            )
        res = align_states(
            fit.fit_id,
            fit.means_original,
            self.canonical,
            min_confidence=self.cfg.min_alignment_confidence,
        )
        if res.status is AlignmentStatus.OK:
            self.canonical = roll_forward(self.canonical, res, fit.means_original)
        return res


def _labels_mixture(
    model: ModelName,
    fit: GmmFit | HmmFit,
    alignment: AlignmentResult | None,
    frame: AsOfFeatureFrame,
    times: Sequence[datetime],
) -> list[tuple[datetime, str]]:
    if alignment is None or alignment.status is not AlignmentStatus.OK:
        return []
    mapping = alignment.raw_to_canonical
    obs: list[RegimeObservation] = []
    if isinstance(fit, HmmFit):
        if not times:
            return []
        obs = fit.filtered_states(frame, start=times[0], until=times[-1])
    else:
        for t in times:
            vals = _values(frame, t, fit.config.features)
            if vals is not None:
                obs.append(
                    fit.posterior_state(t, dict(zip(fit.config.features, vals, strict=True)))
                )
    wanted = set(times)
    out: list[tuple[datetime, str]] = []
    for o in obs:
        if o.as_of not in wanted:
            continue
        if o.fit_cutoff > o.as_of or o.diagnostic:
            raise RegimeComparisonError(f"{model}: non-contemporaneous state at {o.as_of}")
        raw = o.raw_probabilities or {}
        lab = _argmax({mapping[k]: v for k, v in raw.items()})
        if lab is not None:
            out.append((o.as_of, lab))
    return out


def _segment_stats(
    model: ModelName,
    segment: Segment,
    n_times: int,
    labels: Sequence[tuple[datetime, str]],
    refits: Sequence[RefitRecord],
    excluded: int,
    score: ScoreFn | None,
) -> SegmentStats:
    seq = [lab for _, lab in sorted(labels)]
    n = len(seq)
    counts = Counter(seq)
    spells = sum(1 for i, s in enumerate(seq) if i == 0 or s != seq[i - 1])
    switches = max(spells - 1, 0)
    confs = [r.min_confidence for r in refits if r.min_confidence is not None]
    status = Counter(r.status for r in refits)
    return SegmentStats(
        model=model,
        segment=segment,
        n_times=n_times,
        n_labeled=n,
        coverage=n / n_times if n_times else 0.0,
        occupancy={k: counts[k] / n for k in sorted(counts)} if n else {},
        n_spells=spells,
        mean_duration=n / spells if spells else None,
        switch_rate=switches / (n - 1) if n > 1 else None,
        n_refits=len(refits),
        n_ok=status[AlignmentStatus.OK.value],
        n_ambiguous=status[AlignmentStatus.AMBIGUOUS.value],
        n_state_count_changed=status[AlignmentStatus.STATE_COUNT_CHANGED.value],
        excluded_alignment=excluded,
        min_confidence=min(confs) if confs else None,
        mean_confidence=float(np.mean(confs)) if confs else None,
        score=score(sorted(labels)) if (score is not None and labels) else None,
    )


def _agreement(
    labels: dict[ModelName, list[tuple[datetime, str]]],
) -> dict[str, dict[str, float | None]]:
    maps = {m: dict(v) for m, v in labels.items()}
    out: dict[str, dict[str, float | None]] = {}
    for a in maps:
        out[a] = {}
        for b in maps:
            common = sorted(set(maps[a]) & set(maps[b]))
            out[a][b] = (
                sum(maps[a][t] == maps[b][t] for t in common) / len(common) if common else None
            )
    return out


def compare_regime_models(
    frame: AsOfFeatureFrame,
    folds: Sequence[ChronoSplit],
    config: ComparisonConfig,
    *,
    policy: ComparisonSelectionPolicy | None = None,
    score: ScoreFn | None = None,
) -> RegimeComparison:
    """Fit every model on identical folds; select on validation; report test separately."""
    policy = policy or ComparisonSelectionPolicy()
    if not folds:
        raise RegimeComparisonError("at least one fold is required")
    if any(f.validation is None for f in folds):
        raise RegimeComparisonError("model comparison needs a validation range in every fold")
    if policy.criterion == "score" and score is None:
        raise RegimeComparisonError("criterion 'score' requires a score function")
    ordered = sorted(folds, key=lambda f: f.fold)
    feats = config.features
    rule_states = {s.as_of: s for s in classify_frame(frame, config.rule)}

    labels: dict[Segment, dict[ModelName, list[tuple[datetime, str]]]] = {
        "validation": {m: [] for m in config.models},
        "test": {m: [] for m in config.models},
    }
    refits: list[RefitRecord] = []
    excluded: dict[tuple[ModelName, Segment], int] = Counter()
    n_times: dict[Segment, int] = Counter()
    aligners = {m: _Aligner(config) for m in ("gmm", "hmm")}

    for fold in ordered:
        assert fold.validation is not None
        for segment, cutoff_day, rng in (
            ("validation", fold.train.end, fold.validation),
            ("test", fold.fit_cutoff, fold.test),
        ):
            seg: Segment = segment  # type: ignore[assignment]
            cutoff = _close(cutoff_day)
            times = [t for t in frame.decision_times if _in(t, rng)]
            if any(t <= cutoff for t in times):
                raise RegimeComparisonError("segment overlaps its fit cutoff")
            n_times[seg] += len(times)
            for model in config.models:
                fit_id = f"cmp-{model}-f{fold.fold}-{seg}"
                if model == "rule":
                    for t in times:
                        st = rule_states.get(t)
                        if st is not None and st.status is QuadrantStatus.OK and st.label:
                            labels[seg][model].append((t, st.label.value))
                elif model == "factor":
                    pca = fit_macro_pca(
                        frame, feats, cutoff, n_components=config.factor_components, fit_id=fit_id
                    )
                    load = np.array(pca.loadings)
                    for fs in pca.factor_states(frame):
                        if fs.as_of in set(times):
                            z = np.array(fs.scores) @ load
                            labels[seg][model].append((fs.as_of, classify(z[0], z[1], 0, 0).value))
                    refits.append(
                        RefitRecord(
                            model=model,
                            fold=fold.fold,
                            segment=seg,
                            fit_id=fit_id,
                            fit_cutoff=cutoff,
                            status="sign_invariant",
                            min_confidence=None,
                            mapping={},
                        )
                    )
                else:
                    fit: GmmFit | HmmFit
                    if model == "gmm":
                        fit = fit_gmm(
                            frame,
                            GmmConfig(
                                features=feats, n_components=config.n_states, seed=config.seed
                            ),
                            cutoff,
                            fit_id,
                        )
                    else:
                        fit = fit_hmm(
                            frame,
                            HmmConfig(features=feats, n_states=config.n_states, seed=config.seed),
                            cutoff,
                            fit_id,
                        )
                    res = aligners[model].align(fit)
                    assert res is not None
                    got = _labels_mixture(model, fit, res, frame, times)
                    if res.status is not AlignmentStatus.OK:
                        excluded[(model, seg)] += len(times)
                    labels[seg][model].extend(got)
                    confs = [m.alignment_confidence for m in res.mappings]
                    refits.append(
                        RefitRecord(
                            model=model,
                            fold=fold.fold,
                            segment=seg,
                            fit_id=fit_id,
                            fit_cutoff=cutoff,
                            status=res.status.value,
                            min_confidence=min(confs) if confs else None,
                            mapping=dict(res.raw_to_canonical) if res.mappings else {},
                        )
                    )

    def table(seg: Segment) -> tuple[SegmentStats, ...]:
        return tuple(
            _segment_stats(
                m,
                seg,
                n_times[seg],
                labels[seg][m],
                [
                    r
                    for r in refits
                    if r.model == m and r.segment == seg and r.status != "sign_invariant"
                ],
                excluded[(m, seg)],
                score,
            )
            for m in config.models
        )

    # --- selection: validation only, frozen before any test statistic is computed ---
    val = table("validation")
    eligible = tuple(
        s.model
        for s in val
        if s.coverage >= policy.min_coverage
        and (s.mean_duration or 0.0) >= policy.min_mean_duration
        and s.n_ambiguous + s.n_state_count_changed <= policy.max_ambiguous_refits
    )

    def key(s: SegmentStats) -> float:
        v = s.score if policy.criterion == "score" else s.mean_duration
        return float("-inf") if v is None else float(v)

    ranked = sorted((s for s in val if s.model in eligible), key=lambda s: (-key(s), s.model))
    selected = ranked[0].model if ranked else None
    sel_payload: dict[str, Any] = {
        "validation": [s.model_dump(mode="json") for s in val],
        "policy": policy.model_dump(mode="json"),
        "selected": selected,
    }
    selection_hash = hashlib.sha256(canonical_json(sel_payload).encode()).hexdigest()

    test = table("test")
    return RegimeComparison(
        config=config,
        policy=policy,
        folds=tuple(ordered),
        validation=val,
        test=test,
        agreement={
            "validation": _agreement(labels["validation"]),
            "test": _agreement(labels["test"]),
        },
        refits=tuple(refits),
        eligible=eligible,
        selected=selected,
        selection_hash=selection_hash,
        selection_note=(
            "selected on validation statistics only; test statistics are reported for every "
            "model and were computed after the selection was frozen"
        ),
    )
