"""Task 7.12: reproducible research report builder."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from fakes_eval import RF_ZERO, rf_zero, suite
from macrosignal.domain.manifest import ConfigRecord, ResearchRun, ResearchSnapshot, stable_hash
from macrosignal.evaluation.metrics import strategy_metrics
from macrosignal.evaluation.search_registry import SearchRegistry
from macrosignal.evaluation.selection_bias import selection_disclosure
from macrosignal.reporting.report import (
    Finding,
    PitCheck,
    ReportError,
    ReportFigure,
    ReportInputs,
    ReportSection,
    ReportTable,
    SourceProvenance,
    build_report,
    load_report_metadata,
    metrics_table,
)

COMMIT = "0123456789abcdef0123456789abcdef01234567"
T0 = datetime(2026, 12, 8, tzinfo=UTC)


def _run() -> ResearchRun:
    snap = ResearchSnapshot.create(
        as_of=datetime(2023, 12, 29, 21, tzinfo=UTC),
        input_snapshot_ids=["syn_SPY", "syn_TLT", "syn_GLD"],
        config_hash=stable_hash({"syn": 1}),
        code_commit=COMMIT,
        created_at=T0,
    )
    configs = {
        s: ConfigRecord.from_content(s, "inline", {"slot": s})
        for s in ("feature", "regime", "signal", "portfolio", "execution")
    }
    return ResearchRun.create(
        snapshot=snap,
        protocol_id="H0_synthetic",
        protocol_version="1",
        configs=configs,
        search_registry_id="search_report",
        seed=5,
        code_commit=COMMIT,
        created_at=T0,
    )


def _selection():  # type: ignore[no-untyped-def]
    reg = SearchRegistry("search_report", selection_metric="sharpe", created_at=T0)
    for i, name in enumerate(("signal_full", "no_regime", "no_trend")):
        vid = reg.register("suite", {"member": name}, {"member": "signal_weight"}, registered_at=T0)
        reg.record(vid, "validation", 0.1 * i, recorded_at=T0)
    reg.freeze_selection(frozen_at=T0 + timedelta(hours=1))
    return reg, selection_disclosure(reg)


def _inputs(**overrides):  # type: ignore[no-untyped-def]
    s = suite()
    rf = rf_zero()
    rows = {}
    for name in ("equal_weight", "static", "signal_full"):
        m = strategy_metrics(s.results[name], rf, RF_ZERO)
        rows[name] = m.net["base"].model_dump(mode="json")
    nav = s.results["signal_full"].nav("base")
    bench = s.results["static"].nav("base")
    reg, disc = _selection()
    base = {
        "title": "Synthetic research report",
        "run": _run(),
        "created_at": T0,
        "sources": (
            SourceProvenance(
                source="synthetic",
                series_id="SPY",
                snapshot_id="syn_SPY",
                availability_precision="exact_timestamp",
            ),
        ),
        "pit_checks": (PitCheck(name="availability_gate", passed=True, detail="0 violations"),),
        "tables": (
            ReportTable(
                name="data_coverage",
                section=ReportSection.DATA_INTEGRITY,
                title="Coverage",
                columns=("asset", "first", "last"),
                rows=({"asset": "SPY", "first": "2021-01-04", "last": "2023-12-29"},),
            ),
            metrics_table(
                "backtest_net",
                ReportSection.BACKTESTS,
                "Net performance (base costs)",
                rows,
                ("cagr", "ann_vol", "sharpe", "max_drawdown"),
            ),
        ),
        "figures": (
            ReportFigure(
                name="nav",
                section=ReportSection.BACKTESTS,
                title="NAV (net, base costs)",
                series={
                    "signal_full": tuple((d.isoformat(), v) for d, v in nav.items()),
                    "60/40": tuple((d.isoformat(), v) for d, v in bench.items()),
                },
            ),
        ),
        "findings": (
            Finding(
                section=ReportSection.REGIMES,
                title="Regime persistence",
                outcome="positive",
                statement="regimes persist",
            ),
            Finding(
                section=ReportSection.ROBUSTNESS,
                title="Signal vs 60/40",
                outcome="null",
                statement="difference not significant",
                estimate=0.01,
                ci_low=-0.02,
                ci_high=0.04,
                n=750,
            ),
        ),
        "skipped": {ReportSection.EVENT_STUDIES: "synthetic market has no release calendar"},
        "limitations": ("synthetic data only",),
        "selection": disc,
        "search_registry_hash": reg.registry_hash,
    }
    base.update(overrides)
    return ReportInputs(**base)


def test_report_is_complete_and_traceable(tmp_path) -> None:
    man = build_report(_inputs(), tmp_path / "r")
    md = (tmp_path / "r" / "report.md").read_text()
    for title in (
        "Data integrity",
        "Point-in-time methodology",
        "Regimes",
        "Event studies",
        "Backtests",
        "Robustness",
        "Selection bias",
        "Null and negative results",
        "Limitations",
    ):
        assert f"## {title}" in md
    assert "max(available_at) <= t" in md
    assert "Not run: synthetic market has no release calendar" in md
    assert "Signal vs 60/40** (null)" in md.split("## Null and negative results")[1]
    assert "3 variant(s)" in md
    meta = load_report_metadata(tmp_path / "r")
    run = _run()
    assert meta["run_id"] == run.run_id and meta["snapshot_id"] == run.snapshot_id
    assert set(meta["config_hashes"]) == {"feature", "regime", "signal", "portfolio", "execution"}
    assert meta["sources"][0]["snapshot_id"] == "syn_SPY"
    assert meta["findings"]["null"] == 1
    assert meta["report_hash"] == man.report_hash
    assert (tmp_path / "r" / "figures" / "nav.svg").read_text().startswith("<svg")
    assert "sharpe" in (tmp_path / "r" / "tables" / "backtest_net.csv").read_text()


def test_report_is_deterministic(tmp_path) -> None:
    a = build_report(_inputs(), tmp_path / "a")
    b = build_report(_inputs(), tmp_path / "b")
    assert a.report_hash == b.report_hash
    assert (tmp_path / "a" / "report.md").read_text() == (tmp_path / "b" / "report.md").read_text()


def test_sharpe_requires_search_context(tmp_path) -> None:
    with pytest.raises(ReportError, match="selection-bias"):
        build_report(_inputs(selection=None), tmp_path / "x")


def test_silent_sections_and_failed_pit_block(tmp_path) -> None:
    with pytest.raises(ReportError, match="event_studies"):
        build_report(_inputs(skipped={}), tmp_path / "x")
    bad = (PitCheck(name="availability_gate", passed=False, detail="2 violations"),)
    with pytest.raises(ReportError, match="blocked"):
        build_report(_inputs(pit_checks=bad), tmp_path / "y")


def test_registry_must_match_run(tmp_path) -> None:
    reg = SearchRegistry("other", selection_metric="sharpe", created_at=T0)
    with pytest.raises(ReportError, match="search registry"):
        build_report(_inputs(selection=selection_disclosure(reg)), tmp_path / "x")
