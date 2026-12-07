"""Market-session resolver (Task 6.1)."""

from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from macrosignal.backtest.sessions import CalendarKindError, SessionResolver
from macrosignal.calendar.trading import UsTradingCalendar

NY = ZoneInfo("America/New_York")
R = SessionResolver(UsTradingCalendar())


def test_rolls_over_weekends_and_holidays() -> None:
    # 2026-07-03 (Fri) is the observed Independence Day holiday.
    assert R.session_on_or_after(date(2026, 7, 3)) == date(2026, 7, 6)
    assert R.session_on_or_before(date(2026, 7, 5)) == date(2026, 7, 2)
    assert R.session_on_or_after(date(2026, 7, 6)) == date(2026, 7, 6)
    assert R.next_session(date(2026, 7, 2)) == date(2026, 7, 6)
    assert R.previous_session(date(2026, 7, 6)) == date(2026, 7, 2)
    assert R.offset(date(2026, 7, 2), 2) == date(2026, 7, 7)
    assert R.offset(date(2026, 7, 7), -2) == date(2026, 7, 2)
    with pytest.raises(ValueError):
        R.offset(date(2026, 7, 4), 1)
    assert R.session_days_between(date(2026, 7, 2), date(2026, 7, 7)) == 2


def test_instant_resolution() -> None:
    # CPI-style 08:30 release on a session: earliest open is the same day, the
    # last closed session is the previous one.
    t = datetime(2026, 6, 10, 8, 30, tzinfo=NY)
    assert R.first_open_after(t) == date(2026, 6, 10)
    assert R.first_close_after(t) == date(2026, 6, 10)
    assert R.last_closed_session(t) == date(2026, 6, 9)
    # Exactly at the open / close: strictly-after rules move to the next session.
    assert R.first_open_after(datetime(2026, 6, 10, 9, 30, tzinfo=NY)) == date(2026, 6, 11)
    assert R.first_close_after(datetime(2026, 6, 10, 16, tzinfo=NY)) == date(2026, 6, 11)
    assert R.last_closed_session(datetime(2026, 6, 10, 16, tzinfo=NY)) == date(2026, 6, 10)
    # Saturday instant.
    sat = datetime(2026, 6, 13, 12, tzinfo=NY)
    assert R.first_open_after(sat) == date(2026, 6, 15)
    assert R.last_closed_session(sat) == date(2026, 6, 12)


def test_early_close_and_timezones() -> None:
    # Day after Thanksgiving 2026 (Nov 27) closes at 13:00 ET.
    t = datetime(2026, 11, 27, 14, tzinfo=NY)
    assert R.last_closed_session(t) == date(2026, 11, 27)
    assert R.first_close_after(t) == date(2026, 11, 30)
    utc = datetime(2026, 6, 10, 20, 30, tzinfo=ZoneInfo("UTC"))  # 16:30 ET
    assert R.last_closed_session(utc) == date(2026, 6, 10)
    with pytest.raises(ValueError, match="timezone-aware"):
        R.first_open_after(datetime(2026, 6, 10, 8))


def test_rejects_release_calendars() -> None:
    class ReleaseCalendar:
        name = "bls"

    with pytest.raises(CalendarKindError, match="macro release"):
        SessionResolver(ReleaseCalendar())  # type: ignore[arg-type]
