"""Task 8.6: cross-asset event study view."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest

from fakes_dashboard import app_test, write_run
from macrosignal.dashboard import event_view as ev
from macrosignal.domain.market import AdjustmentPolicy, PriceField
from macrosignal.event_study.daily_windows import DailyWindow, EventWindowReturn, WindowStatus
from macrosignal.event_study.statistics import EventStudySettings

RNG = np.random.default_rng(1)
SETTINGS = EventStudySettings(min_sample=5, n_bootstrap=200, seed=3)
EVENTS = {
    f"cpi-{i}": {
        "release_family": "CPI" if i % 2 else "NFP",
        "event_time": datetime(2024, 1, 10, 13, 30, tzinfo=UTC) + timedelta(days=30 * i),
        "event_time_precision": "exact_timestamp",
        "release_stage": "initial",
        "surprise_z": float(RNG.normal()),
        "regime": "growth_disinflation" if i < 12 else "slowdown_inflation",
        "contaminated": i == 3,
    }
    for i in range(24)
}
WINDOWS = [
    EventWindowReturn(
        release_id=rid,
        asset_id=asset,
        window=DailyWindow.ONE_DAY,
        price_field=PriceField.CLOSE,
        adjustment_policy=AdjustmentPolicy.SPLIT_AND_DIVIDEND_ADJUSTED,
        status=WindowStatus.OK,
        start_session=date(2024, 1, 9),
        end_session=date(2024, 1, 10),
        simple_return=float(RNG.normal(0, 0.01)),
    )
    for rid in EVENTS
    for asset in ("SPY", "TLT")
]
ROWS = ev.window_rows(WINDOWS, EVENTS)
STATS = ev.stats_rows(ROWS, SETTINGS)
META = [ev.meta_row(frequency="daily", price_convention="adjusted close", settings=SETTINGS)]


def test_rows_carry_event_declarations() -> None:
    r = ROWS[0]
    for k in ("event_time", "event_time_precision", "release_stage", "surprise_bucket", "regime"):
        assert r[k] is not None
    assert sum(r["contaminated"] for r in ROWS) == 2


def test_stats_have_sample_sizes_and_cis() -> None:
    assert {(s["asset_id"], s["window"]) for s in STATS} == {("SPY", "1d"), ("TLT", "1d")}
    for s in STATS:
        assert s["n"] >= 0 and "ci_low" in s and "small_sample" in s
        if s["small_sample"]:
            assert s["ci_low"] is None
    excluded = sum(s["n_contaminated_excluded"] for s in STATS)
    assert excluded == 2


def test_filters_and_intraday_block() -> None:
    cpi = ev.filter_rows(ROWS, release_family=["CPI"], asset_id=["SPY"])
    assert cpi and all(r["release_family"] == "CPI" and r["asset_id"] == "SPY" for r in cpi)
    assert not ev.intraday_allowed(META)
    assert ev.intraday_allowed([dict(META[0], market_data_frequency="intraday")])
    with pytest.raises(ev.EventPanelError):
        ev.meta_row(frequency="30min", price_convention="x", settings=SETTINGS)
    with pytest.raises(ev.EventPanelError):
        ev.window_rows([WINDOWS[0].model_copy(update={"frequency": "intraday"})], EVENTS)


def test_page_blocks_intraday_for_daily_run(tmp_path: Path) -> None:
    panels = {ev.META_PANEL: META, ev.WINDOW_PANEL: ROWS, ev.STATS_PANEL: STATS}
    write_run(tmp_path, panels, with_backtest=False)
    at = app_test(tmp_path, "Event study")
    assert not at.exception
    assert any("Intraday views are blocked" in i.value for i in at.info)
