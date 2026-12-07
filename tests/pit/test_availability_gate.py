"""Blocking decision-time availability gate (Task 6.5)."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from fakes import make_observation
from fakes_regime import synthetic_frame
from macrosignal.backtest.gate import (
    AvailabilityGate,
    AvailabilityGateError,
    GateInput,
    inputs_from_cells,
    inputs_from_observations,
    inputs_from_regimes,
)
from macrosignal.domain.regime import ProbabilityType, RegimeObservation, StateKind

NY = ZoneInfo("America/New_York")
T = datetime(2026, 6, 10, 16, tzinfo=NY)


def _regime(as_of: datetime, cutoff: datetime, smoothed: bool = False) -> RegimeObservation:
    return RegimeObservation(
        as_of=as_of,
        fit_id="hmm_k2",
        model_version="1",
        fit_cutoff=cutoff,
        probability_type=ProbabilityType.SMOOTHED if smoothed else ProbabilityType.FILTERED,
        kind=StateKind.PROBABILITY_VECTOR,
        raw_probabilities={0: 0.4, 1: 0.6},
        diagnostic=smoothed,
    )


def test_passes_when_everything_was_known() -> None:
    cpi = make_observation(
        "CPIAUCSL", date(2026, 5, 1), date(2026, 5, 31), 320.0, T - timedelta(hours=7, minutes=30)
    )
    gate = AvailabilityGate()
    rec = gate.check(
        T,
        [
            *inputs_from_observations([cpi]),
            *inputs_from_regimes([_regime(T - timedelta(hours=1), T - timedelta(days=30))]),
            GateInput(source="market", feature="SPY close", available_at=T),  # boundary is ok
        ],
    )
    assert rec.n_inputs == 3 and rec.max_available_at == T
    assert rec.latest_input == "market/SPY close" and gate.records == [rec]


def test_blocks_and_names_every_offender() -> None:
    late = make_observation(
        "PAYEMS", date(2026, 5, 1), date(2026, 5, 31), 1.0, T + timedelta(minutes=1)
    )
    ok = make_observation("UNRATE", date(2026, 4, 1), date(2026, 4, 30), 4.1, T - timedelta(days=9))
    gate = AvailabilityGate()
    with pytest.raises(AvailabilityGateError) as exc:
        gate.check(
            T,
            [
                *inputs_from_observations([late, ok]),
                *inputs_from_regimes([_regime(T + timedelta(days=1), T - timedelta(days=1))]),
            ],
        )
    v = exc.value.violations
    assert [(x.source, x.feature) for x in v] == [
        ("fred_alfred", "PAYEMS[2026-05-31]"),
        ("regime:filtered", "hmm_k2"),
    ]
    assert "PAYEMS" in str(exc.value) and "decision_time=2026-06-10T16:00:00-04:00" in str(
        exc.value
    )
    assert gate.records == []  # nothing recorded for a blocked decision


def test_smoothed_states_are_always_blocked() -> None:
    with pytest.raises(AvailabilityGateError, match="future-informed"):
        AvailabilityGate().check(
            T, inputs_from_regimes([_regime(T - timedelta(days=5), T - timedelta(days=30), True)])
        )


def test_feature_frame_rows_pass_the_gate() -> None:
    frame, _ = synthetic_frame(30)
    gate = AvailabilityGate()
    for t in frame.decision_times:
        gate.check(t, inputs_from_cells(frame.row(t)))
    assert len(gate.records) == 30
    t0 = frame.decision_times[0]
    with pytest.raises(AvailabilityGateError):
        gate.check(t0 - timedelta(days=1, seconds=1), inputs_from_cells(frame.row(t0)))


def test_requires_aware_decision_time_and_has_no_disable_switch() -> None:
    with pytest.raises(ValueError):
        AvailabilityGate().check(datetime(2026, 6, 10, 16), [])
    assert not any("disable" in n or "enabled" in n for n in dir(AvailabilityGate()))
