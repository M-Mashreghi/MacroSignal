"""Task 8.9: Typer CLI stages and the one-command offline demo."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from fakes_dashboard import app_test
from macrosignal.artifacts import ArtifactRegistry
from macrosignal.cli import app
from macrosignal.dashboard.app import PAGES
from macrosignal.dashboard.store import RunStore
from macrosignal.data.build import build_fred_data
from macrosignal.data.fred import MissingCredentialError

RUNNER = CliRunner()


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    for var in ("MACROSIGNAL_FRED_API_KEY", "FRED_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("MACROSIGNAL_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("MACROSIGNAL_REPORTS_DIR", str(tmp_path / "reports"))
    return tmp_path


def _ok(*args: str) -> str:
    res = RUNNER.invoke(app, list(args))
    assert res.exit_code == 0, res.output
    return res.output


def test_stage_sequence_builds_traceable_run(workspace: Path) -> None:
    out = RUNNER.invoke(app, ["features", "build"])
    assert out.exit_code == 1 and "run the previous pipeline stage" in out.output
    assert "OK: synthetic data snapshot" in _ok("data", "build")
    assert "OK: feature frame" in _ok("features", "build")
    assert "OK: regime fits" in _ok("regimes", "fit")
    assert "OK: backtest" in _ok("backtest", "run")
    report = _ok("report", "build")
    assert "OK: report" in report
    reg = ArtifactRegistry(workspace / "data", workspace / "reports")
    runs = RunStore(reg).list_runs()
    assert len(runs) == 1 and runs[0].has_backtest and runs[0].has_bundle and runs[0].integrity_ok
    loaded = RunStore(reg).load(runs[0].run_id)
    for panel in ("macro_snapshot", "releases", "regimes", "event_stats", "portfolio_daily"):
        assert loaded.panel(panel), panel
    rel = loaded.panel("releases")
    assert {r["label"] for r in rel} == {"forecast_error"}  # free-research mode
    meta = json.loads(reg.read_files(f"{runs[0].run_id}.report")["report.json"])
    assert meta["run_id"] == runs[0].run_id and meta["search_summary"]["n_variants"] == 6
    # every artifact in the registry verifies
    assert all(reg.verify(r.artifact_id) for r in reg.records())
    # every dashboard page renders the demo run without an exception
    for page in PAGES:
        assert not app_test(workspace, page).exception, page


def test_fred_build_fails_clearly_without_key(workspace: Path) -> None:
    res = RUNNER.invoke(app, ["data", "build", "--source", "fred", "--series", "CPIAUCSL"])
    assert res.exit_code == 2
    assert "FRED_API_KEY is not configured" in res.output
    assert "macrosignal demo" in res.output
    assert not (workspace / "data" / "registry").exists()


def test_unknown_source(workspace: Path) -> None:
    res = RUNNER.invoke(app, ["data", "build", "--source", "bloomberg"])
    assert res.exit_code == 2 and "unknown source" in res.output


def test_fred_builder_persists_initial_releases(tmp_path: Path, fake_fred) -> None:  # type: ignore[no-untyped-def]
    import httpx

    from fakes import FAKE_TIME

    reg = ArtifactRegistry(tmp_path / "data", tmp_path / "reports")
    with pytest.raises(MissingCredentialError):
        build_fred_data(reg, None, ["SYNTHCPI"])
    recs = build_fred_data(
        reg,
        "test-key-not-real",
        ["SYNTHCPI"],
        transport=httpx.MockTransport(fake_fred),
        clock=lambda: FAKE_TIME,
    )
    assert len(recs) == 1 and recs[0].metadata["stage"] == "initial"
    obs = json.loads(reg.read_files(recs[0].artifact_id)["observations.json"])
    assert obs and all(o["release_stage"] == "initial" for o in obs)
    raw = [r for r in reg.records() if r.kind.value == "raw_snapshot"]
    assert raw  # every HTTP response persisted as a raw snapshot
    text = "".join(p.read_text("utf-8", "ignore") for p in tmp_path.rglob("*") if p.is_file())
    assert "test-key-not-real" not in text
