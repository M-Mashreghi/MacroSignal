"""Rolling-window walk-forward engine (Task 6.4)."""

from __future__ import annotations

from datetime import date, datetime

import pytest

from macrosignal.backtest.sessions import SessionResolver
from macrosignal.backtest.splits import walk_forward_splits
from macrosignal.backtest.walk_forward import (
    HistoryView,
    RollingWalkForwardEngine,
    TimedRow,
    WalkForwardEngine,
)
from macrosignal.calendar.trading import UsTradingCalendar

R = SessionResolver(UsTradingCalendar())
KW = dict(minimum_train_years=2, validation_years=1, test_step_months=6)
PLAN = walk_forward_splits(date(2015, 1, 1), date(2019, 12, 31), R, window="rolling", **KW)
DAYS = R.sessions(date(2014, 1, 1), date(2019, 12, 31))  # includes pre-sample history
ROWS = [TimedRow(R.close_time(d), float(i)) for i, d in enumerate(DAYS)]


def fit(view: HistoryView, cutoff: datetime, fit_id: str) -> tuple[datetime, datetime, int]:
    rows = view.rows
    return rows[0].available_at, rows[-1].available_at, len(rows)


def predict(model: tuple[datetime, datetime, int], view: HistoryView, t: datetime) -> int:
    return model[2]


def _engine():  # type: ignore[no-untyped-def]
    return RollingWalkForwardEngine(PLAN, R, fit, predict, fit_id_prefix="roll")


def test_fixed_length_windows_and_bounds() -> None:
    res = _engine().run(ROWS)
    lengths = [(f.train_end - f.train_start).days for f in res.fits]
    assert max(lengths) - min(lengths) <= 6  # same calendar length up to session snapping
    for f in res.fits:
        assert f.window == "rolling" and R.is_session(f.train_start)
        assert f.n_rows == len(R.sessions(f.train_start, f.train_end))
        assert f.n_rows_dropped_before_window == DAYS.index(f.train_start)
    for segment in ("validation", "test"):
        starts = [f.train_start for f in res.fits if f.segment == segment]
        assert starts == sorted(starts) and len(set(starts)) == len(starts)
    assert res.fits[0].train_start > date(2015, 1, 1)
    # Test refits shift the window forward by the validation length.
    v, t = res.fits[0], res.fits[1]
    assert v.segment == "validation" and t.segment == "test"
    assert t.train_end == PLAN.folds[0].fit_cutoff and t.train_start > v.train_start


def test_refit_schedule_matches_fits() -> None:
    engine = _engine()
    sched = engine.refit_schedule()
    res = engine.run(ROWS)
    assert [(f.fit_id, f.train_start, f.train_end, f.cutoff) for f in res.fits] == sched


def test_old_and_future_rows_handled_deterministically() -> None:
    res = _engine().run(ROWS)
    rec = res.fits[2]
    old_changed = [
        TimedRow(r.available_at, -1.0) if r.available_at.date() < rec.train_start else r
        for r in ROWS
    ]
    future_changed = [
        TimedRow(r.available_at, -1.0) if r.available_at > rec.cutoff else r for r in ROWS
    ]
    base = [p.value for p in res.predictions if p.fit_id == rec.fit_id]
    for rows in (old_changed, future_changed, list(reversed(ROWS))):
        again = _engine().run(rows)
        assert [p.value for p in again.predictions if p.fit_id == rec.fit_id] == base
        assert again.fits[2] == rec
    assert _engine().run(ROWS).result_hash == res.result_hash


def test_engine_and_plan_window_must_match() -> None:
    with pytest.raises(ValueError, match="rolling"):
        WalkForwardEngine(PLAN, R, fit, predict)
    expanding = walk_forward_splits(date(2015, 1, 1), date(2019, 12, 31), R, **KW)
    with pytest.raises(ValueError, match="expanding"):
        RollingWalkForwardEngine(expanding, R, fit, predict)
