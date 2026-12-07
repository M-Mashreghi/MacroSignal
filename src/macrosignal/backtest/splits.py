"""Chronological train / validation / test splits for walk-forward research.

A :class:`ChronoSplit` is one fold with explicit, ordered, non-overlapping
date ranges ``train <= validation < test`` (validation optional).  A
:class:`SplitPlan` is the full set of folds of a run; it is serializable
(:meth:`SplitPlan.to_record`) and content-hashed so the run manifest stores the
exact definition used.

:func:`walk_forward_splits` generates folds from a ``WalkForwardSplitSpec``
(``minimum_train_years``, ``validation_years``, ``test_step_months``):

* the first fold's training window covers at least ``minimum_train_years`` and
  ``min_train_sessions`` trading sessions (the minimum-history requirement);
* each next fold moves the test window forward by ``test_step_months``;
* ``expanding`` training windows always start at the sample start,
  ``rolling`` windows keep a fixed length of ``rolling_train_years``;
* every boundary is snapped to trading sessions; test windows never overlap
  and the last one is truncated at the sample end.

Random splits are not offered: strategy evaluation is chronological only.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Literal

from dateutil.relativedelta import relativedelta  # type: ignore[import-untyped]
from pydantic import BaseModel, ConfigDict, Field, model_validator

from macrosignal.backtest.sessions import SessionResolver
from macrosignal.domain.manifest import stable_hash


class SplitError(ValueError):
    """A split definition is overlapping, unordered or lacks history."""


class DateRange(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    start: date
    end: date

    @model_validator(mode="after")
    def _check(self) -> DateRange:
        if self.end < self.start:
            raise ValueError(f"range end {self.end} is before start {self.start}")
        return self

    def contains(self, d: date) -> bool:
        return self.start <= d <= self.end


class ChronoSplit(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    fold: int = Field(ge=0)
    window: Literal["expanding", "rolling"]
    train: DateRange
    validation: DateRange | None
    test: DateRange

    @model_validator(mode="after")
    def _check(self) -> ChronoSplit:
        last = self.train.end
        if self.validation is not None:
            if self.validation.start <= last:
                raise ValueError("validation must start after training ends (no overlap)")
            last = self.validation.end
        if self.test.start <= last:
            raise ValueError("test must start after training/validation end (no overlap)")
        return self

    @property
    def fit_cutoff(self) -> date:
        """Last date whose data may be used for model selection in this fold."""
        return self.validation.end if self.validation else self.train.end


class SplitPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    window: Literal["expanding", "rolling"]
    sample: DateRange
    min_train_sessions: int
    calendar: str
    folds: tuple[ChronoSplit, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _check(self) -> SplitPlan:
        for a, b in zip(self.folds, self.folds[1:], strict=False):
            if b.test.start <= a.test.end:
                raise ValueError(f"test windows of folds {a.fold} and {b.fold} overlap")
        for f in self.folds:
            if f.train.start < self.sample.start or f.test.end > self.sample.end:
                raise ValueError(f"fold {f.fold} leaves the sample")
        return self

    @property
    def plan_hash(self) -> str:
        return stable_hash(self.model_dump(mode="json"))

    def to_record(self) -> dict[str, Any]:
        return {"plan_hash": self.plan_hash, **self.model_dump(mode="json")}


def walk_forward_splits(
    sample_start: date,
    sample_end: date,
    resolver: SessionResolver,
    *,
    minimum_train_years: int,
    validation_years: int,
    test_step_months: int,
    window: Literal["expanding", "rolling"] = "expanding",
    rolling_train_years: int | None = None,
    min_train_sessions: int = 252,
) -> SplitPlan:
    if window == "rolling":
        if rolling_train_years is None:
            rolling_train_years = minimum_train_years
        if rolling_train_years < minimum_train_years:
            raise SplitError("rolling_train_years must be >= minimum_train_years")
    start = resolver.session_on_or_after(sample_start)
    end = resolver.session_on_or_before(sample_end)
    folds: list[ChronoSplit] = []
    k = 0
    while True:
        # Boundaries are anchored on the declared sample start (not cumulative), so
        # month-end arithmetic never drifts across folds.
        train_end_raw = (
            sample_start
            + relativedelta(years=minimum_train_years, months=k * test_step_months)
            - timedelta(days=1)
        )
        train_end = resolver.session_on_or_before(train_end_raw)
        validation = None
        last = train_end
        if validation_years:
            v_start = resolver.next_session(train_end)
            v_end = resolver.session_on_or_before(
                sample_start
                + relativedelta(
                    years=minimum_train_years + validation_years, months=k * test_step_months
                )
                - timedelta(days=1)
            )
            validation = DateRange(start=v_start, end=v_end)
            last = v_end
        t_start = resolver.next_session(last)
        if t_start > end:
            break
        t_end_raw = sample_start + relativedelta(
            years=minimum_train_years + validation_years, months=(k + 1) * test_step_months
        )
        t_end = min(resolver.session_on_or_before(t_end_raw - timedelta(days=1)), end)
        if window == "expanding":
            train_start = start
        else:
            assert rolling_train_years is not None
            train_start = resolver.session_on_or_after(
                sample_start
                + relativedelta(
                    years=minimum_train_years - rolling_train_years,
                    months=k * test_step_months,
                )
            )
            train_start = max(train_start, start)
        n_train = len(resolver.sessions(train_start, train_end))
        if n_train < min_train_sessions:
            raise SplitError(
                f"fold {len(folds)}: {n_train} training sessions < minimum {min_train_sessions}"
            )
        folds.append(
            ChronoSplit(
                fold=len(folds),
                window=window,
                train=DateRange(start=train_start, end=train_end),
                validation=validation,
                test=DateRange(start=t_start, end=t_end),
            )
        )
        if t_end >= end:
            break
        k += 1
    if not folds:
        raise SplitError(
            f"sample {start}..{end} is too short for {minimum_train_years}y training "
            f"+ {validation_years}y validation"
        )
    return SplitPlan(
        window=window,
        sample=DateRange(start=start, end=end),
        min_train_sessions=min_train_sessions,
        calendar=resolver.name,
        folds=tuple(folds),
    )


def split_plan_from_config(
    spec: Any,
    sample_start: date,
    sample_end: date,
    resolver: SessionResolver,
    *,
    rolling_train_years: int | None = None,
    min_train_sessions: int = 252,
) -> SplitPlan:
    """Build a plan from a ``WalkForwardSplitSpec`` (``configs/research/walk_forward.yaml``)."""
    return walk_forward_splits(
        sample_start,
        sample_end,
        resolver,
        minimum_train_years=spec.minimum_train_years,
        validation_years=spec.validation_years,
        test_step_months=spec.test_step_months,
        window=spec.type,
        rolling_train_years=rolling_train_years,
        min_train_sessions=min_train_sessions,
    )
