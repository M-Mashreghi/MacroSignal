"""Event-to-trade timeline policy for daily backtests.

A :class:`ResolvedTimeline` makes every step of a decision explicit::

    information_time <= signal_time <= decision_time < execution_time <= mark_time

and records the signal session, execution session and execution field.  Daily
execution presets (``RETURN_AND_EXECUTION_CONTRACT.md``) are resolved through
the trading :class:`SessionResolver`:

* ``next_session_close`` - the signal belongs to the first session whose close
  is after the decision; fill at the close of the **next** session;
* ``next_session_open`` - fill at the first session **open** strictly after the
  decision (requires documented open-price semantics);
* ``same_day_close`` - fill at the first session close strictly after the
  decision; the decision must precede that close by ``min_lead`` (default
  15 minutes), otherwise the fill rolls to the next session's close.

The mark time is the close of the execution session.  Same-bar execution - a
fill at or before the decision instant, or a ``same_day_close`` fill without
the required lead - is impossible by construction and rejected with
:class:`TimelineError` when requested explicitly.

:func:`scheduled_timeline` covers the routine case of a decision taken at a
fixed time of a signal session (by default at its close for the ``next_*``
presets and ``min_lead`` before its close for ``same_day_close``).
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from pydantic import AwareDatetime, BaseModel, ConfigDict

from macrosignal.backtest.sessions import SessionResolver
from macrosignal.domain.execution import (
    DecisionTimeline,
    ExecutionPreset,
    ExecutionPresetName,
    get_execution_preset,
)
from macrosignal.domain.market import PriceField

DEFAULT_MIN_LEAD = timedelta(minutes=15)


class TimelineError(ValueError):
    """The requested event-to-trade timeline is impossible."""


class ResolvedTimeline(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    preset: ExecutionPresetName
    execution_field: PriceField
    signal_session: date
    execution_session: date
    timeline: DecisionTimeline

    @property
    def decision_time(self) -> AwareDatetime:
        return self.timeline.decision_time

    @property
    def execution_time(self) -> AwareDatetime:
        return self.timeline.execution_time


def _preset(preset: ExecutionPreset | str) -> ExecutionPreset:
    return preset if isinstance(preset, ExecutionPreset) else get_execution_preset(preset)


def resolve_timeline(
    information_time: datetime,
    preset: ExecutionPreset | str,
    resolver: SessionResolver,
    *,
    signal_delay: timedelta = timedelta(0),
    decision_delay: timedelta = timedelta(0),
    min_lead: timedelta = DEFAULT_MIN_LEAD,
) -> ResolvedTimeline:
    """Resolve the earliest valid trade for information known at ``information_time``."""
    p = _preset(preset)
    if signal_delay < timedelta(0) or decision_delay < timedelta(0) or min_lead < timedelta(0):
        raise TimelineError("delays and lead must be non-negative")
    signal_time = information_time + signal_delay
    decision_time = signal_time + decision_delay
    if p.name is ExecutionPresetName.NEXT_SESSION_OPEN:
        execution_session = resolver.first_open_after(decision_time)
        signal_session = resolver.last_closed_session(decision_time)
        execution_time = resolver.open_time(execution_session)
    elif p.name is ExecutionPresetName.SAME_DAY_CLOSE:
        execution_session = resolver.first_close_after(decision_time)
        if resolver.close_time(execution_session) - decision_time < min_lead:
            execution_session = resolver.next_session(execution_session)
        signal_session = execution_session
        execution_time = resolver.close_time(execution_session)
    else:
        signal_session = resolver.first_close_after(decision_time)
        execution_session = resolver.next_session(signal_session)
        execution_time = resolver.close_time(execution_session)
    return ResolvedTimeline(
        preset=p.name,
        execution_field=p.execution_field,
        signal_session=signal_session,
        execution_session=execution_session,
        timeline=DecisionTimeline(
            information_time=information_time,
            signal_time=signal_time,
            decision_time=decision_time,
            execution_time=execution_time,
            mark_time=resolver.close_time(execution_session),
        ),
    )


def scheduled_timeline(
    signal_session: date,
    preset: ExecutionPreset | str,
    resolver: SessionResolver,
    *,
    min_lead: timedelta = DEFAULT_MIN_LEAD,
    information_time: datetime | None = None,
) -> ResolvedTimeline:
    """Timeline of a routine decision on ``signal_session``."""
    p = _preset(preset)
    if not resolver.is_session(signal_session):
        raise TimelineError(f"{signal_session} is not a trading session")
    close = resolver.close_time(signal_session)
    if p.name is ExecutionPresetName.SAME_DAY_CLOSE:
        decision_time = close - min_lead
        execution_session = signal_session
        execution_time = close
    else:
        decision_time = close
        execution_session = resolver.next_session(signal_session)
        execution_time = (
            resolver.open_time(execution_session)
            if p.name is ExecutionPresetName.NEXT_SESSION_OPEN
            else resolver.close_time(execution_session)
        )
    info = information_time if information_time is not None else decision_time
    if info > decision_time:
        raise TimelineError(
            f"information at {info.isoformat()} is after the decision {decision_time.isoformat()}"
        )
    return ResolvedTimeline(
        preset=p.name,
        execution_field=p.execution_field,
        signal_session=signal_session,
        execution_session=execution_session,
        timeline=DecisionTimeline(
            information_time=info,
            signal_time=decision_time,
            decision_time=decision_time,
            execution_time=execution_time,
            mark_time=resolver.close_time(execution_session),
        ),
    )


def check_fill(
    decision_time: datetime,
    execution_session: date,
    preset: ExecutionPreset | str,
    resolver: SessionResolver,
    *,
    min_lead: timedelta = DEFAULT_MIN_LEAD,
) -> None:
    """Reject an explicitly requested fill that would be same-bar or earlier."""
    p = _preset(preset)
    fill = (
        resolver.open_time(execution_session)
        if p.execution_field is PriceField.OPEN
        else resolver.close_time(execution_session)
    )
    if fill <= decision_time:
        raise TimelineError(
            f"fill at {fill.isoformat()} is not after the decision {decision_time.isoformat()}"
        )
    if p.name is ExecutionPresetName.SAME_DAY_CLOSE and fill - decision_time < min_lead:
        raise TimelineError(
            f"same-day close fill needs the decision {min_lead} before the close "
            f"({decision_time.isoformat()} vs {fill.isoformat()})"
        )
    if p.session_offset == 1 and p.name is ExecutionPresetName.NEXT_SESSION_CLOSE:
        if execution_session <= resolver.first_close_after(decision_time):
            raise TimelineError(
                f"next_session_close fill on {execution_session} is the signal bar itself"
            )
