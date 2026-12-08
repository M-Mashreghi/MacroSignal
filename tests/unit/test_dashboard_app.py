"""Task 8.1: Streamlit app smoke test (headless AppTest)."""

from __future__ import annotations

from pathlib import Path

from fakes_dashboard import app_test, write_run


def test_app_without_runs(tmp_path: Path) -> None:
    at = app_test(tmp_path)
    assert not at.exception
    assert any("No completed runs" in i.value for i in at.info)


def test_app_shows_run_metadata(tmp_path: Path) -> None:
    _, run = write_run(tmp_path, {"demo_panel": [{"x": 1}]}, with_backtest=False)
    at = app_test(tmp_path)
    assert not at.exception
    assert run.run_id in at.sidebar.selectbox[0].value
    assert at.success  # integrity ok banner
