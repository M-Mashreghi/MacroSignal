"""Task 8.1: Streamlit app smoke test (headless AppTest)."""

from __future__ import annotations

from pathlib import Path

from streamlit.testing.v1 import AppTest

from fakes_dashboard import write_run

APP = """
import sys
from macrosignal.artifacts import ArtifactRegistry
from macrosignal.dashboard.app import main
from macrosignal.dashboard.store import RunStore
main(RunStore(ArtifactRegistry(sys.argv_data, sys.argv_reports)))
"""


def _app(tmp_path: Path) -> AppTest:
    code = APP.replace("sys.argv_data", repr(str(tmp_path / "data"))).replace(
        "sys.argv_reports", repr(str(tmp_path / "reports"))
    )
    return AppTest.from_string(code, default_timeout=60)


def test_app_without_runs(tmp_path: Path) -> None:
    at = _app(tmp_path).run()
    assert not at.exception
    assert any("No completed runs" in i.value for i in at.info)


def test_app_shows_run_metadata(tmp_path: Path) -> None:
    _, run = write_run(tmp_path, {"demo_panel": [{"x": 1}]}, with_backtest=False)
    at = _app(tmp_path).run()
    assert not at.exception
    assert run.run_id in at.sidebar.selectbox[0].value
    assert at.success  # integrity ok banner
