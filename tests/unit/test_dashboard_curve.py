"""Task 8.4: yield curve and macro transformation view."""

from __future__ import annotations

import calendar
from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from fakes_dashboard import app_test, write_run
from macrosignal.dashboard import curve_view as cv
from macrosignal.data.treasury import CurveType, parse_treasury_csv
from macrosignal.domain import MacroObservation
from macrosignal.features.curve_shape import build_curve_shape_features
from macrosignal.features.transformations import transform

NY = ZoneInfo("America/New_York")
FIX = Path(__file__).resolve().parents[1] / "fixtures" / "treasury"
RET = datetime(2026, 10, 20, tzinfo=UTC)
NOM = parse_treasury_csv(
    (FIX / "nominal.csv").read_text("utf-8"),
    CurveType.NOMINAL,
    snapshot_id="raw_nom",
    retrieved_at=RET,
)
REAL = parse_treasury_csv(
    (FIX / "real.csv").read_text("utf-8"), CurveType.REAL, snapshot_id="raw_real", retrieved_at=RET
)
TIMES = [datetime(2026, 10, 16, 9, 0, tzinfo=NY), datetime(2026, 10, 17, 9, 0, tzinfo=NY)]


def _obs(year: int, month: int, value: float) -> MacroObservation:
    end = date(year, month, calendar.monthrange(year, month)[1])
    ny, nm = (year + 1, 1) if month == 12 else (year, month + 1)
    data: dict[str, Any] = {
        "source": "synthetic",
        "series_id": "SYN",
        "retrieved_at": RET,
        "source_snapshot_id": f"snap_{month}",
        "adapter_version": "t",
        "release_stage": "initial",
        "reference_start": date(year, month, 1),
        "reference_end": end,
        "value": value,
        "units": "index",
        "frequency": "monthly",
        "seasonal_adjustment": "seasonally_adjusted",
        "availability": {
            "available_at": datetime.combine(date(ny, nm, 12), time(8, 30), tzinfo=NY),
            "precision": "exact_timestamp",
        },
    }
    return MacroObservation.model_validate(data)


def test_curve_rows_use_only_knowable_curves() -> None:
    rows = cv.curve_rows([NOM, REAL], TIMES)
    first = [r for r in rows if r["as_of"] == TIMES[0].isoformat()]
    # the 10/16 curve is not knowable on the morning of 10/16
    assert {r["observation_date"] for r in first} == {"2026-10-15"}
    assert all(r["late_day_only"] for r in rows)
    cv.check_chronology(rows)


def test_curve_features_and_missing_reasons() -> None:
    sets = [build_curve_shape_features([NOM, REAL], t) for t in TIMES]
    rows = cv.curve_feature_rows(sets)
    day1 = cv.at(rows, TIMES[0].isoformat())
    missing = {r["feature"]: r["missing_reason"] for r in day1 if r["value"] is None}
    assert missing["nominal_slope_30y_5y"] == "missing maturities: nominal 30Y"
    present = [r for r in day1 if r["value"] is not None]
    assert all(r["availability_precision"] == "inferred_eod" for r in present)
    assert all(r["feature_version"] for r in present)


def test_chronology_violation_refused() -> None:
    rows = cv.curve_rows([NOM], TIMES[:1])
    bad = [dict(rows[0], available_at=datetime(2026, 10, 16, 23, 59, tzinfo=NY).isoformat())]
    with pytest.raises(cv.CurvePanelError):
        cv.check_chronology(bad)


def test_transformation_definitions() -> None:
    obs = [_obs(2025, m, 100 + m) for m in range(1, 13)]
    vals = transform(obs, "mom_pct", series_key="cpi")
    rows = cv.transformation_rows(vals)
    assert len(rows) == 1
    r = rows[0]
    assert r["transformation"] == "mom_pct" and r["units"] == "percent_mom"
    assert r["seasonal_adjustment"] == "seasonally_adjusted" and r["lag_periods"] == 1
    assert "x_t/x_{t-1}" in r["formula"]


def test_page_renders(tmp_path: Path) -> None:
    sets = [build_curve_shape_features([NOM, REAL], t) for t in TIMES]
    panels = {
        cv.CURVE_PANEL: cv.curve_rows([NOM, REAL], TIMES),
        cv.FEATURE_PANEL: cv.curve_feature_rows(sets),
        cv.TRANSFORM_PANEL: cv.transformation_rows(
            transform([_obs(2025, m, 100 + m) for m in range(1, 13)], "mom_pct", series_key="cpi")
        ),
    }
    write_run(tmp_path, panels, with_backtest=False)
    at = app_test(tmp_path, "Yield curve & transformations")
    assert not at.exception
    assert at.warning  # late-day-only flag
    assert any("inferred_eod" in c.value for c in at.caption)
