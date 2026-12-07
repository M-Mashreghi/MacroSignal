"""Blocking decision-time availability gate.

Before every simulated decision at ``t`` the gate enforces the golden rule

    max(required_input.available_at) <= t

over every input the decision uses: macro observations, as-of feature cells,
expectations, regime states (whose ``as_of`` and ``fit_cutoff`` must both be
known by ``t``; smoothed / diagnostic states are always refused) and any other
stamped input.  A violation **blocks the run**: :class:`AvailabilityGateError`
lists every offending source, feature and timestamp.  There is no switch to
disable the gate - the backtest simulator calls it for each decision and the
walk-forward config pins ``integrity.strict_pit: true``.

Each passed check returns a :class:`GateRecord` (decision time, number of
inputs, latest availability and the input that set it) for the decision audit
trail.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime

from pydantic import AwareDatetime, BaseModel, ConfigDict

from macrosignal.domain import MacroObservation
from macrosignal.domain.expectation import ConsensusExpectation, ModelForecast, ProxyExpectation
from macrosignal.domain.regime import RegimeObservation
from macrosignal.features.frame import PanelCell


class GateInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    source: str
    feature: str
    available_at: AwareDatetime
    precision: str | None = None
    note: str | None = None


class GateViolation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    source: str
    feature: str
    available_at: AwareDatetime
    decision_time: AwareDatetime
    reason: str


class GateRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    decision_time: AwareDatetime
    n_inputs: int
    max_available_at: AwareDatetime | None
    latest_input: str | None


class AvailabilityGateError(RuntimeError):
    """Inputs were not available at the decision time; the run is blocked."""

    def __init__(self, violations: list[GateViolation]) -> None:
        self.violations = violations
        lines = [
            f"{v.source}/{v.feature} available_at={v.available_at.isoformat()} "
            f"decision_time={v.decision_time.isoformat()} ({v.reason})"
            for v in violations
        ]
        super().__init__("availability gate blocked the run: " + "; ".join(lines))


# --- adapters -------------------------------------------------------------------------


def inputs_from_observations(observations: Iterable[MacroObservation]) -> list[GateInput]:
    return [
        GateInput(
            source=o.source,
            feature=f"{o.series_id}[{o.reference_end.isoformat()}]",
            available_at=o.availability.available_at,
            precision=o.availability.precision.value,
        )
        for o in observations
    ]


def inputs_from_cells(cells: Mapping[str, PanelCell] | Iterable[PanelCell]) -> list[GateInput]:
    values = cells.values() if isinstance(cells, Mapping) else cells
    return [
        GateInput(
            source=f"feature:{c.kind.value}",
            feature=c.feature_name,
            available_at=c.available_at,
            precision=c.availability_precision.value,
        )
        for c in values
    ]


def inputs_from_expectations(
    expectations: Iterable[ConsensusExpectation | ModelForecast | ProxyExpectation],
) -> list[GateInput]:
    return [
        GateInput(
            source=f"expectation:{e.expectation_type.value}",
            feature=f"{e.release_id}",
            available_at=e.availability.available_at,
            precision=e.availability.precision.value,
        )
        for e in expectations
    ]


def inputs_from_regimes(states: Iterable[RegimeObservation]) -> list[GateInput]:
    out: list[GateInput] = []
    for s in states:
        note = "diagnostic/smoothed" if s.diagnostic else None
        out.append(
            GateInput(
                source=f"regime:{s.probability_type.value}",
                feature=s.fit_id,
                available_at=max(s.as_of, s.fit_cutoff),
                note=note,
            )
        )
    return out


# --- gate ---------------------------------------------------------------------------------


class AvailabilityGate:
    """Non-optional PIT gate; every call either passes or raises."""

    def __init__(self) -> None:
        self.records: list[GateRecord] = []

    def check(self, decision_time: datetime, inputs: Iterable[GateInput]) -> GateRecord:
        if decision_time.tzinfo is None or decision_time.utcoffset() is None:
            raise ValueError("decision_time must be timezone-aware")
        items = list(inputs)
        violations = [
            GateViolation(
                source=i.source,
                feature=i.feature,
                available_at=i.available_at,
                decision_time=decision_time,
                reason=f"available {i.available_at - decision_time} after the decision",
            )
            for i in items
            if i.available_at > decision_time
        ]
        violations.extend(
            GateViolation(
                source=i.source,
                feature=i.feature,
                available_at=i.available_at,
                decision_time=decision_time,
                reason="future-informed diagnostic input is never allowed in a decision",
            )
            for i in items
            if i.note == "diagnostic/smoothed"
        )
        if violations:
            raise AvailabilityGateError(violations)
        latest = max(items, key=lambda i: i.available_at, default=None)
        record = GateRecord(
            decision_time=decision_time,
            n_inputs=len(items),
            max_available_at=latest.available_at if latest else None,
            latest_input=f"{latest.source}/{latest.feature}" if latest else None,
        )
        self.records.append(record)
        return record
