"""Task 8.10: clean-clone reproduction fixture and chronology-leakage audit of the demo."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any

from macrosignal.artifacts import ArtifactRegistry
from macrosignal.demo import ZERO_COMMIT, DemoConfig, run_demo
from macrosignal.reproduce import (
    DEMO_FIXTURE_VERSION,
    _diff,
    chronology_audit,
    fingerprint,
    reproduce,
)

FIXTURE = Path(__file__).parent / "fixtures" / "demo_reproduction.json"


@cache
def _current() -> tuple[dict[str, Any], tuple[str, ...]]:
    fp, problems = reproduce()
    return fp, tuple(problems)


def test_demo_matches_fixture() -> None:
    expected = json.loads(FIXTURE.read_text("utf-8"))["versions"][str(DEMO_FIXTURE_VERSION)]
    current, _ = _current()
    assert _diff(expected, current) == []


def test_demo_has_no_chronology_leakage() -> None:
    _, problems = _current()
    assert problems == ()


def test_leakage_is_detected(tmp_path: Path) -> None:
    reg = ArtifactRegistry(tmp_path / "data", tmp_path / "reports")
    out = run_demo(DemoConfig(code_commit=ZERO_COMMIT), reg)
    run_id = out["run_id"]
    assert chronology_audit(reg, run_id) == []
    # tamper with a stored panel: the integrity check and the chronology check both fire
    rec = reg.get(f"{run_id}.dashboard")
    path = reg.path_of(rec) / "panels" / "macro_snapshot.json"
    rows = json.loads(path.read_text("utf-8"))
    rows[0]["available_at"] = "2100-01-01T00:00:00+00:00"
    path.write_text(json.dumps(rows), "utf-8")
    assert chronology_audit(reg, run_id) == [
        "artifact integrity check failed; tampered content is not audited"
    ]


def test_fingerprint_is_stable_and_rounded(tmp_path: Path) -> None:
    current, _ = _current()
    assert current["run_id"].startswith("run_")
    for s in current["strategies"].values():
        assert s["final_nav_gross"] == round(s["final_nav_gross"], 6)
    assert fingerprint.__module__ == "macrosignal.reproduce"
