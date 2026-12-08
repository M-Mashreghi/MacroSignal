"""Task 8.1: dashboard foundation, run selector and integrity status."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fakes_dashboard import make_run, write_run
from macrosignal.artifacts import ArtifactRegistry
from macrosignal.dashboard.bundle import BundleError, bundle_id, write_dashboard_bundle
from macrosignal.dashboard.store import RunIntegrityError, RunStore

PANEL = {"demo_panel": [{"x": 1}, {"x": 2}]}


def test_lists_and_loads_completed_run(tmp_path: Path) -> None:
    reg, run = write_run(tmp_path, PANEL)
    store = RunStore(reg)
    runs = store.list_runs()
    assert [r.run_id for r in runs] == [run.run_id]
    s = runs[0]
    assert s.has_backtest and s.has_bundle and s.integrity_ok
    loaded = store.load(run.run_id)
    assert loaded.run is not None and loaded.run.run_id == run.run_id
    assert loaded.panel("demo_panel") == [
        {"run_id": run.run_id, "x": 1},
        {"run_id": run.run_id, "x": 2},
    ]
    meta = loaded.metadata()
    assert meta["snapshot_id"] == run.snapshot_id
    assert set(meta["config_hashes"]) == {"feature", "regime", "signal", "portfolio", "execution"}
    assert loaded.backtest_manifest is not None
    assert loaded.backtest_table("summary.json")


def test_tampered_artifact_is_flagged_and_refused(tmp_path: Path) -> None:
    reg, run = write_run(tmp_path, PANEL)
    rec = reg.get(bundle_id(run.run_id))
    path = reg.path_of(rec) / "panels" / "demo_panel.json"
    path.write_text(json.dumps([{"run_id": run.run_id, "x": 999}]))
    store = RunStore(reg)
    s = store.list_runs()[0]
    assert not s.integrity_ok
    with pytest.raises(RunIntegrityError):
        store.load(run.run_id).panel("demo_panel")
    # the untouched backtest artifact is still readable
    assert store.load(run.run_id).backtest_manifest is not None


def test_store_is_read_only(tmp_path: Path) -> None:
    reg, run = write_run(tmp_path, PANEL)
    before = sorted(p for p in tmp_path.rglob("*") if p.is_file())
    stamps = {p: p.stat().st_mtime_ns for p in before}
    store = RunStore(reg)
    loaded = store.load(run.run_id)
    loaded.metadata()
    loaded.panel("demo_panel")
    after = sorted(p for p in tmp_path.rglob("*") if p.is_file())
    assert after == before and all(p.stat().st_mtime_ns == stamps[p] for p in after)


def test_bundle_refuses_foreign_rows(tmp_path: Path) -> None:
    reg = ArtifactRegistry(tmp_path / "d", tmp_path / "r")
    run = make_run()
    with pytest.raises(BundleError):
        write_dashboard_bundle(reg, run, {"p": [{"run_id": "other"}]}, created_at=run.created_at)
    with pytest.raises(BundleError):
        write_dashboard_bundle(reg, run, {"Bad-Name": []}, created_at=run.created_at)


def test_empty_registry_lists_nothing(tmp_path: Path) -> None:
    assert RunStore(ArtifactRegistry(tmp_path / "d", tmp_path / "r")).list_runs() == []
