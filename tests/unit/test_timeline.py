"""Signal / decision / execution timeline policy (Task 6.6)."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from macrosignal.backtest.sessions import SessionResolver
from macrosignal.backtest.timeline import (
    TimelineError,
    check_fill,
    resolve_timeline,
    scheduled_timeline,
)
from macrosignal.calendar.trading import UsTradingCalendar
from macrosignal.domain.execution import DecisionTimeline
from macrosignal.domain.market import PriceField

NY = ZoneInfo("America/New_York")
R = SessionResolver(UsTradingCalendar())
CPI = datetime(2026, 6, 10, 8, 30, tzinfo=NY)  # Wednesday pre-open release


def test_next_session_close_from_event() -> None:
    rt = resolve_timeline(CPI, "next_session_close", R)
    assert rt.signal_session == date(2026, 6, 10) and rt.execution_session == date(2026, 6, 11)
    assert rt.execution_time == datetime(2026, 6, 11, 16, tzinfo=NY)
    assert rt.timeline.mark_time == rt.execution_time and rt.execution_field is PriceField.CLOSE
    tl = rt.timeline
    assert tl.information_time <= tl.signal_time <= tl.decision_time < tl.execution_time


def test_next_session_open_and_same_day_close() -> None:
    rt = resolve_timeline(CPI, "next_session_open", R)
    assert rt.execution_session == date(2026, 6, 10)  # first open after 08:30 is today's
    assert rt.execution_time == datetime(2026, 6, 10, 9, 30, tzinfo=NY)
    assert rt.timeline.mark_time == datetime(2026, 6, 10, 16, tzinfo=NY)
    rt = resolve_timeline(CPI, "same_day_close", R)
    assert rt.execution_session == date(2026, 6, 10)
    # A 15:50 decision lacks the 15-minute lead: the fill rolls to the next close.
    late = resolve_timeline(datetime(2026, 6, 10, 15, 50, tzinfo=NY), "same_day_close", R)
    assert late.execution_session == date(2026, 6, 11)


def test_weekend_holiday_and_early_close_resolution() -> None:
    # Friday-evening information; Monday 2026-01-19 is MLK day.
    fri = datetime(2026, 1, 16, 18, tzinfo=NY)
    rt = resolve_timeline(fri, "next_session_close", R)
    assert rt.signal_session == date(2026, 1, 20) and rt.execution_session == date(2026, 1, 21)
    assert resolve_timeline(fri, "next_session_open", R).execution_session == date(2026, 1, 20)
    # Day after Thanksgiving closes 13:00: a 12:50 decision cannot make that close.
    rt = resolve_timeline(datetime(2026, 11, 27, 12, 50, tzinfo=NY), "same_day_close", R)
    assert rt.execution_session == date(2026, 11, 30)


def test_delays_are_explicit() -> None:
    rt = resolve_timeline(
        CPI, "next_session_open", R, signal_delay=timedelta(hours=1), decision_delay=timedelta(0)
    )
    assert rt.timeline.signal_time == CPI + timedelta(hours=1)
    assert rt.execution_session == date(2026, 6, 11)  # 09:30 open already passed
    with pytest.raises(TimelineError):
        resolve_timeline(CPI, "next_session_open", R, signal_delay=-timedelta(minutes=1))


def test_scheduled_timelines() -> None:
    s = date(2026, 7, 2)  # Thursday before the observed July 3 holiday
    rt = scheduled_timeline(s, "next_session_close", R)
    assert rt.decision_time == datetime(2026, 7, 2, 16, tzinfo=NY)
    assert rt.execution_session == date(2026, 7, 6)
    rt = scheduled_timeline(s, "same_day_close", R)
    assert rt.decision_time == datetime(2026, 7, 2, 15, 45, tzinfo=NY)
    assert rt.execution_session == s
    with pytest.raises(TimelineError, match="not a trading session"):
        scheduled_timeline(date(2026, 7, 3), "next_session_close", R)
    with pytest.raises(TimelineError, match="after the decision"):
        scheduled_timeline(
            s, "next_session_close", R, information_time=datetime(2026, 7, 2, 17, tzinfo=NY)
        )


def test_impossible_same_bar_fills_are_rejected() -> None:
    close = datetime(2026, 6, 10, 16, tzinfo=NY)
    with pytest.raises(TimelineError, match="not after the decision"):
        check_fill(close, date(2026, 6, 10), "same_day_close", R)
    with pytest.raises(TimelineError, match="before the close"):
        check_fill(close - timedelta(minutes=5), date(2026, 6, 10), "same_day_close", R)
    with pytest.raises(TimelineError, match="signal bar"):
        check_fill(CPI, date(2026, 6, 10), "next_session_close", R)
    with pytest.raises(TimelineError):
        check_fill(datetime(2026, 6, 10, 10, tzinfo=NY), date(2026, 6, 10), "next_session_open", R)
    check_fill(CPI, date(2026, 6, 11), "next_session_close", R)
    with pytest.raises(ValidationError, match="same-instant"):
        DecisionTimeline(
            information_time=close,
            signal_time=close,
            decision_time=close,
            execution_time=close,
            mark_time=close,
        )
