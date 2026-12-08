"""Task 8.8: historical decision audit trail."""

from __future__ import annotations

from datetime import datetime, timedelta
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from fakes_dashboard import CREATED, app_test, make_run
from fakes_eval import END, START, STATIC, WEIGHTS, ZERO, market, simulator
from macrosignal.artifacts import ArtifactRegistry
from macrosignal.backtest.ablation import SuiteResult, run_suite, standard_suite
from macrosignal.backtest.costs import CostModel
from macrosignal.backtest.manifest import write_backtest
from macrosignal.backtest.synthetic import synthetic_contract
from macrosignal.config.models import CostSpec
from macrosignal.dashboard import audit_view as av
from macrosignal.dashboard.bundle import write_dashboard_bundle
from macrosignal.dashboard.store import RunStore


@cache
def _suite_and_log() -> tuple[SuiteResult, list[dict[str, Any]]]:
    log: list[dict[str, Any]] = []
    members = [
        m.model_copy(
            update={"strategy": av.record_inputs(m.strategy, m.name, log, {"market": "syn_SPY"})}
        )
        for m in standard_suite(market().components, WEIGHTS, STATIC, ZERO)
        if m.name == "signal_full"
    ]
    return run_suite(simulator(), members, START, END), log


def _store(tmp_path: Path, extra: dict[str, list[dict[str, Any]]] | None = None):  # type: ignore[no-untyped-def]
    suite, log = _suite_and_log()
    reg = ArtifactRegistry(tmp_path / "data", tmp_path / "reports")
    run = make_run()
    write_backtest(
        reg,
        run,
        suite,
        contract=synthetic_contract(),
        costs=CostModel.from_config(CostSpec(base_bps=5, stressed_bps=15)),
        search_registry={"registry_id": run.search_registry_id},
        created_at=CREATED,
    )
    write_dashboard_bundle(reg, run, {av.INPUT_PANEL: log, **(extra or {})}, created_at=CREATED)
    return RunStore(reg).load(run.run_id)


def test_inputs_are_recorded_per_decision() -> None:
    suite, log = _suite_and_log()
    n_dec = len(suite.results["signal_full"].decisions)
    times = {r["decision_time"] for r in log}
    assert len(times) >= n_dec - 1 and all(r["snapshot_id"] == "syn_SPY" for r in log)
    assert all(r["age_at_decision_hours"] >= 0 for r in log)


def test_audit_record_is_complete_and_reproducible(tmp_path: Path) -> None:
    loaded = _store(tmp_path / "a")
    decisions = loaded.backtest_table("decisions.json")
    strategy, t = av.decision_index(decisions)[-1]
    rec = av.audit_record(loaded, strategy, t)
    assert rec["key"]["run_id"] == loaded.run_id
    assert rec["decision"]["target"] and rec["inputs"] and rec["signals"]
    assert rec["execution_policy"]["preset"]["name"] == "next_session_close"
    assert rec["costs"] and rec["rebalance"] is not None
    assert rec["violations"] == []
    again = av.audit_record(_store(tmp_path / "b"), strategy, t)
    assert av.audit_hash(again) == av.audit_hash(rec)


def test_violations_and_unknown_decisions(tmp_path: Path) -> None:
    _, log = _suite_and_log()
    t = log[-1]["decision_time"]
    late = (datetime.fromisoformat(t) + timedelta(hours=1)).isoformat()
    snapshot = [
        {"as_of": t, "feature": "cpi", "value": 1.0, "available_at": late, "stale": False},
    ]
    loaded = _store(tmp_path, {"macro_snapshot": snapshot})
    rec = av.audit_record(loaded, "signal_full", t)
    assert rec["violations"] == ["feature cpi"]
    with pytest.raises(av.AuditError):
        av.audit_record(loaded, "signal_full", "1999-01-01T00:00:00+00:00")


def test_page_renders(tmp_path: Path) -> None:
    _store(tmp_path)
    at = app_test(tmp_path, "Decision audit")
    assert not at.exception
    assert any("Reproduce with run id" in c.value for c in at.caption)
    assert at.success
