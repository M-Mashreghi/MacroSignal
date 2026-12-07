"""Expanding-window walk-forward engine (Task 6.3)."""

from __future__ import annotations

from datetime import date, datetime

import pytest

from macrosignal.backtest.sessions import SessionResolver
from macrosignal.backtest.splits import walk_forward_splits
from macrosignal.backtest.walk_forward import (
    FutureAccessError,
    HistoryView,
    TimedRow,
    WalkForwardEngine,
)
from macrosignal.calendar.trading import UsTradingCalendar

R = SessionResolver(UsTradingCalendar())
PLAN = walk_forward_splits(
    date(2015, 1, 1),
    date(2019, 12, 31),
    R,
    minimum_train_years=2,
    validation_years=1,
    test_step_months=6,
)
DAYS = R.sessions(date(2015, 1, 1), date(2019, 12, 31))
# Each row becomes available at the session close; its value is the day ordinal.
ROWS = [TimedRow(R.close_time(d), float(i)) for i, d in enumerate(DAYS)]


class MeanModel:
    def __init__(self, mean: float, last_seen: datetime, fit_id: str) -> None:
        self.mean, self.last_seen, self.fit_id = mean, last_seen, fit_id


def fit(view: HistoryView, cutoff: datetime, fit_id: str) -> MeanModel:
    rows = view.rows
    assert all(r.available_at <= cutoff for r in rows)
    return MeanModel(sum(r.payload for r in rows) / len(rows), rows[-1].available_at, fit_id)


def predict(model: MeanModel, view: HistoryView, t: datetime) -> dict[str, float]:
    latest = view.until(t)[-1]
    assert latest.available_at <= t
    return {"mean": model.mean, "latest": latest.payload}


def _run(rows=ROWS):  # type: ignore[no-untyped-def]
    return WalkForwardEngine(PLAN, R, fit, predict, fit_id_prefix="mean").run(rows)


def test_fits_use_only_history_up_to_cutoff() -> None:
    res = _run()
    assert len(res.fits) == 2 * len(PLAN.folds)
    for rec in res.fits:
        assert rec.window == "expanding" and rec.train_start == date(2015, 1, 2)
        assert rec.cutoff == R.close_time(rec.train_end)
        assert rec.n_rows == len(R.sessions(rec.train_start, rec.train_end))
    first = res.fits[0]
    assert first.fit_id == "mean-f000-validation-20161230" and first.segment == "validation"
    assert res.fits[1].fit_id == "mean-f000-test-20171229"
    # Changing every value after a fit's cutoff leaves that fit unchanged.
    cutoff = first.cutoff
    tampered = [
        r if r.available_at <= cutoff else TimedRow(r.available_at, r.payload * 100) for r in ROWS
    ]
    p_a = [p for p in _run().predictions if p.fit_id == first.fit_id]
    p_b = [p for p in _run(tampered).predictions if p.fit_id == first.fit_id]
    assert [p.value["mean"] for p in p_a] == [p.value["mean"] for p in p_b]


def test_predictions_are_sequential_and_after_cutoff() -> None:
    res = _run()
    test_days = [p.session for p in res.segment("test")]
    assert test_days == sorted(test_days) and len(test_days) == len(set(test_days))
    assert test_days[0] == PLAN.folds[0].test.start and test_days[-1] == date(2019, 12, 31)
    for p in res.predictions:
        assert p.decision_time > p.fit_cutoff
        assert p.decision_time == R.close_time(p.session)
        # The prediction saw the row of its own session close, never a later one.
        assert p.value["latest"] == float(DAYS.index(p.session))
    by_fit = {f.fit_id: f for f in res.fits}
    assert all(by_fit[p.fit_id].cutoff == p.fit_cutoff for p in res.predictions)


def test_future_access_is_blocked() -> None:
    def peeking(model: MeanModel, view: HistoryView, t: datetime) -> float:
        return view.until(R.close_time(R.next_session(t.date())))[-1].payload  # type: ignore[no-any-return]

    with pytest.raises(FutureAccessError):
        WalkForwardEngine(PLAN, R, fit, peeking).run(ROWS)


def test_deterministic_result_hash_and_plan_type() -> None:
    assert _run().result_hash == _run().result_hash
    assert _run().plan_hash == PLAN.plan_hash
    rolling = walk_forward_splits(
        date(2015, 1, 1),
        date(2019, 12, 31),
        R,
        minimum_train_years=2,
        validation_years=1,
        test_step_months=6,
        window="rolling",
    )
    with pytest.raises(ValueError, match="expanding"):
        WalkForwardEngine(rolling, R, fit, predict)
