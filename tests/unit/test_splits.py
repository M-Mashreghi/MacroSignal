"""Chronological split utilities (Task 6.2)."""

from __future__ import annotations

from datetime import date

import pytest
from pydantic import ValidationError

from macrosignal.backtest.sessions import SessionResolver
from macrosignal.backtest.splits import (
    ChronoSplit,
    DateRange,
    SplitError,
    SplitPlan,
    walk_forward_splits,
)
from macrosignal.calendar.trading import UsTradingCalendar

R = SessionResolver(UsTradingCalendar())


def _plan(**kw):  # type: ignore[no-untyped-def]
    args = dict(minimum_train_years=5, validation_years=1, test_step_months=3)
    args.update(kw)
    return walk_forward_splits(date(2007, 1, 1), date(2014, 12, 31), R, **args)


def test_expanding_folds_are_ordered_and_disjoint() -> None:
    plan = _plan()
    f0 = plan.folds[0]
    assert f0.train == DateRange(start=date(2007, 1, 3), end=date(2011, 12, 30))
    assert f0.validation == DateRange(start=date(2012, 1, 3), end=date(2012, 12, 31))
    assert f0.test.start == date(2013, 1, 2) and f0.test.end == date(2013, 3, 28)
    assert len(plan.folds) == 8 and plan.folds[-1].test.end == date(2014, 12, 31)
    for a, b in zip(plan.folds, plan.folds[1:], strict=False):
        assert b.test.start == R.next_session(a.test.end)  # contiguous, no overlap
        assert b.train.start == a.train.start  # expanding
        assert b.train.end > a.train.end
    for f in plan.folds:
        assert f.train.end < f.validation.start <= f.validation.end < f.test.start  # type: ignore[union-attr]
        for d in (f.train.start, f.train.end, f.test.start, f.test.end):
            assert R.is_session(d)
    assert f0.fit_cutoff == date(2012, 12, 31)


def test_rolling_windows_have_fixed_length() -> None:
    plan = _plan(window="rolling", rolling_train_years=5)
    starts = [f.train.start for f in plan.folds]
    assert starts == sorted(starts) and len(set(starts)) == len(starts)
    for f in plan.folds:
        years = (f.train.end - f.train.start).days / 365.25
        assert 4.9 < years < 5.05
    with pytest.raises(SplitError):
        _plan(window="rolling", rolling_train_years=3)


def test_no_validation_and_minimum_history() -> None:
    plan = _plan(validation_years=0)
    assert plan.folds[0].validation is None
    assert plan.folds[0].test.start == date(2012, 1, 3)
    with pytest.raises(SplitError, match="minimum"):
        _plan(minimum_train_years=1, min_train_sessions=300)
    with pytest.raises(SplitError, match="too short"):
        walk_forward_splits(
            date(2010, 1, 1),
            date(2014, 6, 30),
            R,
            minimum_train_years=5,
            validation_years=0,
            test_step_months=3,
        )


def test_overlaps_are_rejected() -> None:
    with pytest.raises(ValidationError, match="no overlap"):
        ChronoSplit(
            fold=0,
            window="expanding",
            train=DateRange(start=date(2010, 1, 4), end=date(2012, 1, 3)),
            validation=None,
            test=DateRange(start=date(2012, 1, 3), end=date(2012, 6, 1)),
        )
    plan = _plan()
    bad = list(plan.folds)
    bad[1] = bad[1].model_copy(update={"test": bad[0].test})
    with pytest.raises(ValidationError, match="overlap"):
        SplitPlan(**{**plan.model_dump(), "folds": tuple(bad)})


def test_plan_record_is_deterministic() -> None:
    rec = _plan().to_record()
    assert rec["plan_hash"] == _plan().plan_hash and rec["plan_hash"].startswith("sha256:")
    assert rec["calendar"] == "nyse" and rec["folds"][0]["train"]["start"] == "2007-01-03"
    assert SplitPlan.model_validate({k: v for k, v in rec.items() if k != "plan_hash"}) == _plan()


def test_plan_from_walk_forward_config() -> None:
    from macrosignal.backtest.splits import split_plan_from_config
    from macrosignal.config.models import WalkForwardSplitSpec

    spec = WalkForwardSplitSpec(
        type="expanding", minimum_train_years=5, validation_years=1, test_step_months=3
    )
    assert split_plan_from_config(spec, date(2007, 1, 1), date(2014, 12, 31), R) == _plan()
