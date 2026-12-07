"""Backtest run manifest & artifact writer (Task 6.12)."""

from __future__ import annotations

import csv
import io
import json
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
import yaml

from fakes_backtest import (
    CAL,
    RESOLVER,
    START,
    contract,
    returns,
    synthetic_components,
    universe_fn,
)
from macrosignal.artifacts import ArtifactRegistry, ImmutableArtifactError
from macrosignal.backtest.ablation import run_suite, standard_suite
from macrosignal.backtest.costs import CostModel
from macrosignal.backtest.manifest import write_backtest
from macrosignal.backtest.simulator import Simulator
from macrosignal.backtest.splits import walk_forward_splits
from macrosignal.config.models import CostSpec
from macrosignal.domain import CashReturnSpec
from macrosignal.domain.manifest import ConfigRecord, ResearchRun, ResearchSnapshot, stable_hash
from macrosignal.portfolio.allocation import RebalanceSchedule, StaticAllocationSpec
from macrosignal.portfolio.cash import cash_returns
from macrosignal.portfolio.validator import WeightConstraints
from macrosignal.signals.combined import ComponentWeights

ROOT = Path(__file__).resolve().parents[2]
END = date(2024, 9, 30)
ZERO = CashReturnSpec(mode="zero")
COSTS = CostModel.from_config(CostSpec(base_bps=5, stressed_bps=15))
COMMIT = "0123456789abcdef0123456789abcdef01234567"


def _run() -> ResearchRun:
    snap = ResearchSnapshot.create(
        as_of=datetime(2024, 9, 30, 21, tzinfo=UTC),
        input_snapshot_ids=["syn_SPY", "syn_TLT", "syn_GLD"],
        config_hash=stable_hash({"syn": 1}),
        code_commit=COMMIT,
        created_at=datetime(2026, 12, 1, tzinfo=UTC),
    )
    signals = yaml.safe_load((ROOT / "configs/signals/signals_v1.yaml").read_text("utf-8"))
    configs = {
        "feature": ConfigRecord.from_content("feature", "inline", {"version": 1}),
        "regime": ConfigRecord.from_content("regime", "inline", {"model": "synthetic"}),
        "signal": ConfigRecord.from_content("signal", "configs/signals/signals_v1.yaml", signals),
        "portfolio": ConfigRecord.from_content("portfolio", "inline", {"type": "long_flat"}),
        "execution": ConfigRecord.from_content(
            "execution", "inline", contract().model_dump(mode="json")
        ),
    }
    return ResearchRun.create(
        snapshot=snap,
        protocol_id="H0_synthetic",
        protocol_version="1",
        configs=configs,
        search_registry_id="search_syn_001",
        seed=7,
        code_commit=COMMIT,
        created_at=datetime(2026, 12, 1, 1, tzinfo=UTC),
    )


def _suite():  # type: ignore[no-untyped-def]
    sim = Simulator(
        contract=contract(),
        resolver=RESOLVER,
        returns=returns(),
        cash=cash_returns(ZERO, CAL, START, END),
        universe=universe_fn(),
        costs=COSTS,
        constraints=WeightConstraints(),
        schedule=RebalanceSchedule(frequency="monthly"),
    )
    members = standard_suite(
        synthetic_components,
        ComponentWeights(regime=0.5, surprise=0.25, trend=0.25),
        StaticAllocationSpec(name="60_40", weights={"SPY": 0.6, "TLT": 0.4}),
        ZERO,
    )[:4]
    return run_suite(sim, members, START, END)


SEARCH = {"registry_id": "search_syn_001", "variants": [{"name": "signal_full", "n": 1}]}


def _write(registry: ArtifactRegistry, suite, **kw):  # type: ignore[no-untyped-def]
    args = dict(
        contract=contract(),
        costs=COSTS,
        search_registry=SEARCH,
        created_at=datetime(2026, 12, 1, 2, tzinfo=UTC),
        split_plan=walk_forward_splits(
            date(2010, 1, 1),
            date(2014, 12, 31),
            RESOLVER,
            minimum_train_years=3,
            validation_years=1,
            test_step_months=6,
        ),
    )
    args.update(kw)
    return write_backtest(registry, _run(), suite, **args)


def test_manifest_traces_everything(tmp_path: Path) -> None:
    reg = ArtifactRegistry(tmp_path / "data", tmp_path / "reports")
    suite = _suite()
    manifest, record = _write(reg, suite)
    run = _run()
    assert record.artifact_id == run.run_id == manifest.run_id and record.run_id == run.run_id
    assert record.snapshot_id == run.snapshot_id and manifest.code_commit == COMMIT
    assert manifest.protocol == {"protocol_id": "H0_synthetic", "protocol_version": "1"}
    assert manifest.search_registry["registry_id"] == "search_syn_001"
    assert manifest.execution_contract["preset"]["name"] == "next_session_close"
    assert [s["name"] for s in manifest.costs["scenarios"]] == ["base", "stressed"]
    assert manifest.split_plan is not None and manifest.split_plan["plan_hash"].startswith("sha256")
    assert {t.file for t in manifest.tables} == {
        "tables/summary.json",
        "tables/daily_returns.csv",
        "tables/decisions.json",
        "tables/rebalances.json",
    }
    files = reg.read_files(run.run_id)
    on_disk = json.loads(files["manifest.json"])
    assert on_disk["run_id"] == run.run_id and on_disk["status"] == "completed"
    rows = list(csv.DictReader(io.StringIO(files["tables/daily_returns.csv"].decode())))
    assert rows and {r["run_id"] for r in rows} == {run.run_id}
    for name in ("summary", "decisions", "rebalances"):
        assert {r["run_id"] for r in json.loads(files[f"tables/{name}.json"])} == {run.run_id}
    assert reg.verify(run.run_id)


def test_completed_runs_are_never_overwritten(tmp_path: Path) -> None:
    reg = ArtifactRegistry(tmp_path / "data", tmp_path / "reports")
    suite = _suite()
    _, first = _write(reg, suite)
    _, again = _write(reg, suite)  # identical content: idempotent
    assert again == first
    with pytest.raises(ImmutableArtifactError):
        _write(reg, suite, costs=CostModel.from_config(CostSpec(base_bps=1, stressed_bps=2)))


def test_search_registry_must_match_run(tmp_path: Path) -> None:
    reg = ArtifactRegistry(tmp_path / "data", tmp_path / "reports")
    with pytest.raises(ValueError, match="search registry"):
        _write(reg, _suite(), search_registry={"registry_id": "other"})
