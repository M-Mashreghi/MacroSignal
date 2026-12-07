"""Deterministic backtest regression fixture (Task 6.13).

If this test fails, backtest output drifted.  If the change is intended, bump
``BACKTEST_FIXTURE_VERSION`` in ``macrosignal/backtest/regression.py`` and run
``python -m macrosignal.backtest.regression --write
tests/regression/fixtures/backtest_regression.json``; explain the change in the
commit message.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from macrosignal.backtest.regression import (
    BACKTEST_FIXTURE_VERSION,
    fingerprint,
    run_regression_scenario,
    write_fixture,
)

FIXTURE = Path(__file__).parent / "fixtures" / "backtest_regression.json"


@pytest.fixture(scope="module")
def current() -> dict:  # type: ignore[type-arg]
    return fingerprint(run_regression_scenario())


def test_fixture_version_is_current() -> None:
    data = json.loads(FIXTURE.read_text("utf-8"))
    assert data["current_version"] == BACKTEST_FIXTURE_VERSION, (
        "fixture file and BACKTEST_FIXTURE_VERSION disagree; regenerate deliberately"
    )


def test_no_unexplained_drift(current: dict) -> None:  # type: ignore[type-arg]
    expected = json.loads(FIXTURE.read_text("utf-8"))["versions"][str(BACKTEST_FIXTURE_VERSION)]
    for name, values in expected["strategies"].items():
        assert current["strategies"][name] == values, f"{name} drifted"
    assert current["daily_returns_hash"] == expected["daily_returns_hash"]
    assert current == expected


def test_writer_requires_a_version_bump(tmp_path: Path, current: dict) -> None:  # type: ignore[type-arg]
    path = tmp_path / "fixture.json"
    path.write_text(FIXTURE.read_text("utf-8"), "utf-8")
    assert write_fixture(path) == current  # identical: allowed
    data = json.loads(path.read_text("utf-8"))
    data["versions"][str(BACKTEST_FIXTURE_VERSION)]["daily_returns_hash"] = "sha256:" + "0" * 64
    path.write_text(json.dumps(data), "utf-8")
    with pytest.raises(SystemExit, match="bump"):
        write_fixture(path)


def test_scenario_is_sane(current: dict) -> None:  # type: ignore[type-arg]
    s = current["strategies"]
    assert len(s) == 9
    for v in s.values():
        assert v["n_sessions"] == 501 and v["n_rebalances"] > 0
        assert v["final_nav_net"]["stressed"] < v["final_nav_net"]["base"] < v["final_nav_gross"]
    assert s["signal_full"] != s["no_regime"] and s["signal_full"] != s["no_surprise"]
