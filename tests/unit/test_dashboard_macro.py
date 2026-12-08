"""Task 8.2: macro snapshot and ragged-edge freshness view."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest

from fakes_dashboard import app_test, write_run
from fakes_regime import synthetic_frame
from macrosignal.dashboard import macro_view as mv

FRAME, _ = synthetic_frame(n=10)
ROWS = mv.macro_snapshot_rows(FRAME)


def test_rows_expose_ragged_edge_fields() -> None:
    r = ROWS[0]
    for key in (
        "value",
        "available_at",
        "availability_precision",
        "reference_start",
        "age_since_available_days",
        "age_since_reference_days",
        "stale",
    ):
        assert key in r
    assert r["age_since_available_days"] == pytest.approx(1.0)
    assert len(ROWS) == 20


def test_as_of_resolution_never_looks_forward() -> None:
    times = mv.as_of_options(ROWS)
    between = times[3] + timedelta(days=3)
    assert mv.resolve_as_of(ROWS, between) == times[3]
    assert mv.resolve_as_of(ROWS, times[0] - timedelta(seconds=1)) is None
    with pytest.raises(ValueError):
        mv.resolve_as_of(ROWS, datetime(2020, 3, 1))


def test_snapshot_is_exact_and_pit_checked() -> None:
    t = mv.as_of_options(ROWS)[2]
    snap = mv.snapshot_at(ROWS, t)
    assert {r["feature"] for r in snap} == {"growth", "inflation"}
    assert all(r["as_of"] == t.isoformat() for r in snap)
    bad = [dict(snap[0], available_at=(t + timedelta(hours=1)).isoformat())]
    with pytest.raises(mv.SnapshotChronologyError):
        mv.snapshot_at(bad, t)


def test_freshness_summary_and_history() -> None:
    t = mv.as_of_options(ROWS)[2]
    snap = [dict(r) for r in mv.snapshot_at(ROWS, t)]
    snap[0]["stale"] = True
    s = mv.freshness_summary(snap)
    assert s["n_features"] == 2 and s["n_stale"] == 1 and s["stale_features"] == ["growth"]
    assert s["by_precision"] == {"exact_timestamp": 2}
    hist = mv.feature_history(ROWS, "growth")
    assert len(hist) == 10 and hist == sorted(hist, key=lambda h: h["as_of"])


def test_page_reads_only_the_bundle(tmp_path: Path) -> None:
    write_run(tmp_path, {mv.PANEL: ROWS}, with_backtest=False)
    at = app_test(tmp_path, "Macro snapshot")
    assert not at.exception
    assert any("Stored point-in-time snapshot" in c.value for c in at.caption)
