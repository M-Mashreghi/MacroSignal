"""Task 8.3: release / expectation / surprise view."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from fakes_dashboard import app_test, write_run
from macrosignal.dashboard import release_view as rv
from macrosignal.domain import ExpectationType, SurpriseMode
from macrosignal.surprises.engine import SurpriseRecord, SurpriseStatus

T0 = datetime(2024, 1, 11, 13, 30, tzinfo=UTC)


def _rec(i: int, mode: SurpriseMode, status=SurpriseStatus.COMPUTED, **kw) -> SurpriseRecord:  # type: ignore[no-untyped-def]
    etype = {
        SurpriseMode.MARKET_SURPRISE: ExpectationType.CONSENSUS,
        SurpriseMode.FORECAST_ERROR: ExpectationType.MODEL_FORECAST,
        SurpriseMode.PROXY_SURPRISE: ExpectationType.PROXY,
    }[mode]
    computed = status is SurpriseStatus.COMPUTED
    base = dict(
        release_id=f"cpi-{i}",
        release_family="CPI",
        series_key="CPIAUCSL",
        feature_name="headline_cpi__mom_pct",
        mode=mode,
        label=mode.value,
        expectation_type=etype,
        status=status,
        release_at=T0 + timedelta(days=30 * i),
        actual=0.3,
        actual_available_at=T0 + timedelta(days=30 * i),
        actual_stage="initial",
        expected=0.2 if computed else None,
        expectation_provider="fixture" if computed else None,
        expectation_available_at=T0 + timedelta(days=30 * i, hours=-24) if computed else None,
        raw_surprise=0.1 if computed else None,
        units="percent",
    )
    base.update(kw)
    return SurpriseRecord(**base)


RECORDS = [
    _rec(0, SurpriseMode.MARKET_SURPRISE),
    _rec(1, SurpriseMode.MARKET_SURPRISE, SurpriseStatus.MISSING_EXPECTATION),
    _rec(0, SurpriseMode.FORECAST_ERROR),
    _rec(1, SurpriseMode.FORECAST_ERROR),
]


def test_kinds_are_kept_apart() -> None:
    rows = rv.release_rows(RECORDS)
    groups = rv.by_kind(rows)
    assert len(groups["market_surprise"]) == 2 and len(groups["forecast_error"]) == 2
    assert groups["proxy_surprise"] == []
    assert all(r["expectation_type"] == "model_forecast" for r in groups["forecast_error"])
    assert "not a market surprise" in groups["forecast_error"][0]["comparison"]


def test_missing_expectations_are_flagged_not_imputed() -> None:
    rows = rv.release_rows(RECORDS)
    miss = rv.missing(rows)
    assert [r["release_id"] for r in miss] == ["cpi-1"]
    assert miss[0]["raw_surprise"] is None and miss[0]["expected"] is None
    assert rv.summary(rows)["n_missing"] == 1


def test_relabelled_or_post_release_rows_are_refused() -> None:
    row = rv.release_rows([RECORDS[2]])[0]
    with pytest.raises(rv.ReleasePanelError):
        rv.check_row(dict(row, label="market_surprise"))
    late = dict(row, expectation_available_at=row["release_at"])
    with pytest.raises(rv.ReleasePanelError):
        rv.check_row(late)
    with pytest.raises(rv.ReleasePanelError):
        rv.check_row(dict(rv.release_rows([RECORDS[1]])[0], raw_surprise=0.5))


def test_page_renders_sections(tmp_path: Path) -> None:
    write_run(tmp_path, {rv.PANEL: rv.release_rows(RECORDS)}, with_backtest=False)
    at = app_test(tmp_path, "Releases & surprises")
    assert not at.exception
    md = " ".join(m.value for m in at.markdown)
    assert "Market surprise" in md and "Model forecast error" in md
    assert at.warning  # missing expectation flagged
