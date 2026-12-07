"""Market-session resolution for daily backtests.

:class:`SessionResolver` wraps a :class:`UsTradingCalendar` - the *market*
trading calendar.  It deliberately refuses macro release calendars (BLS, BEA,
FOMC adapters): release dates say when information appears, trading sessions
say when it can be acted on, and the two must never be mixed.

Daily semantics (all instants in exchange time, ``America/New_York``):

* :meth:`session_on_or_after` / :meth:`session_on_or_before` - roll a calendar
  date over weekends / holidays;
* :meth:`next_session` / :meth:`previous_session` - strict neighbours;
* :meth:`last_closed_session` - the latest session whose close is at or before
  an instant (the last session with a known closing price);
* :meth:`first_open_after` - the first session whose **open** is strictly after
  an instant (a signal formed at ``t`` can at the earliest be filled there);
* :meth:`first_close_after` - the first session whose **close** is strictly
  after an instant (the earliest closing auction a signal at ``t`` can reach).

Early closes (13:00) are honoured through the calendar's session close.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from macrosignal.calendar.trading import NYSE_TIMEZONE, UsTradingCalendar


class CalendarKindError(TypeError):
    """A non-trading (e.g. macro release) calendar was passed as a trading calendar."""


def _aware(t: datetime) -> datetime:
    if t.tzinfo is None or t.utcoffset() is None:
        raise ValueError("timestamps must be timezone-aware")
    return t.astimezone(NYSE_TIMEZONE)


class SessionResolver:
    def __init__(self, calendar: UsTradingCalendar) -> None:
        if not isinstance(calendar, UsTradingCalendar):
            raise CalendarKindError(
                f"{type(calendar).__name__} is not a market trading calendar; macro release "
                "calendars cannot define trading sessions"
            )
        self.calendar = calendar

    @property
    def name(self) -> str:
        return self.calendar.name

    def is_session(self, day: date) -> bool:
        return self.calendar.is_session(day)

    def sessions(self, start: date, end: date) -> list[date]:
        return self.calendar.sessions(start, end)

    def session_on_or_after(self, day: date) -> date:
        return day if self.calendar.is_session(day) else self.calendar.next_session(day)

    def session_on_or_before(self, day: date) -> date:
        return day if self.calendar.is_session(day) else self.calendar.previous_session(day)

    def next_session(self, day: date) -> date:
        return self.calendar.next_session(day)

    def previous_session(self, day: date) -> date:
        return self.calendar.previous_session(day)

    def offset(self, day: date, n: int) -> date:
        """Move ``n`` sessions from session ``day`` (``n`` may be negative)."""
        if not self.calendar.is_session(day):
            raise ValueError(f"{day} is not a trading session")
        d = day
        for _ in range(abs(n)):
            d = self.calendar.next_session(d) if n > 0 else self.calendar.previous_session(d)
        return d

    def open_time(self, day: date) -> datetime:
        return self.calendar.session_open(day)

    def close_time(self, day: date) -> datetime:
        return self.calendar.session_close(day)

    def last_closed_session(self, t: datetime) -> date:
        local = _aware(t)
        d = self.session_on_or_before(local.date())
        while self.calendar.session_close(d) > local:
            d = self.calendar.previous_session(d)
        return d

    def first_open_after(self, t: datetime) -> date:
        local = _aware(t)
        d = self.session_on_or_after(local.date())
        while self.calendar.session_open(d) <= local:
            d = self.calendar.next_session(d)
        return d

    def first_close_after(self, t: datetime) -> date:
        local = _aware(t)
        d = self.session_on_or_after(local.date())
        while self.calendar.session_close(d) <= local:
            d = self.calendar.next_session(d)
        return d

    def session_days_between(self, start: date, end: date) -> int:
        """Number of sessions in ``(start, end]``."""
        if end < start:
            raise ValueError("end before start")
        return len(self.calendar.sessions(start + timedelta(days=1), end))
