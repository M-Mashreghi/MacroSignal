"""Backtest run manifest and immutable artifact writer.

:func:`build_backtest_manifest` assembles everything needed to trace a result
back to its inputs:

* the :class:`ResearchRun` (run id, snapshot id, protocol id / version,
  embedded configs and their hashes, seed, code commit, search registry id);
* the split plan record and every model fit id with its cutoff;
* the return / execution contract record and the cost model;
* the search registry record (every configuration tried);
* the decision count, rebalance count and availability-gate summary per
  strategy;
* the list of result tables with their content hashes.

:func:`write_backtest` writes the manifest and the result tables (summary,
daily returns, decisions, rebalances) as one ``backtest`` artifact whose id is
the run id.  Every table row carries ``run_id``.  The artifact registry
refuses to overwrite a completed run with different content
(:class:`~macrosignal.artifacts.ImmutableArtifactError`); writing identical
content again is a no-op.
"""

from __future__ import annotations

import csv
import hashlib
import io
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from pydantic import AwareDatetime, BaseModel, ConfigDict

from macrosignal.artifacts import ArtifactKind, ArtifactRecord, ArtifactRegistry, dump_json_bytes
from macrosignal.backtest.ablation import SuiteResult
from macrosignal.backtest.contract import contract_record
from macrosignal.backtest.costs import CostModel
from macrosignal.backtest.splits import SplitPlan
from macrosignal.backtest.walk_forward import FitRecord
from macrosignal.domain import ReturnExecutionContract
from macrosignal.domain.manifest import ResearchRun, stable_hash

MANIFEST_VERSION = "1"


class TableRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    file: str
    rows: int
    sha256: str


class BacktestManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    manifest_version: str
    status: str
    run_id: str
    run: dict[str, Any]
    snapshot_id: str
    protocol: dict[str, str]
    code_commit: str
    seed: int
    search_registry: dict[str, Any]
    split_plan: dict[str, Any] | None
    model_fits: tuple[dict[str, Any], ...]
    execution_contract: dict[str, Any]
    costs: dict[str, Any]
    strategies: tuple[dict[str, Any], ...]
    tables: tuple[TableRecord, ...]
    created_at: AwareDatetime

    @property
    def manifest_hash(self) -> str:
        return stable_hash(self.model_dump(mode="json", exclude={"created_at"}))


def _csv(rows: Sequence[Mapping[str, Any]]) -> bytes:
    if not rows:
        return b""
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=list(rows[0]), lineterminator="\n")
    w.writeheader()
    for r in rows:
        w.writerow(r)
    return buf.getvalue().encode("utf-8")


def _tables(run_id: str, suite: SuiteResult) -> dict[str, tuple[bytes, int]]:
    summary = [{"run_id": run_id, **r.model_dump(mode="json")} for r in suite.rows]
    returns = [{"run_id": run_id, **r} for r in suite.returns_table()]
    decisions = [
        {"run_id": run_id, "strategy": name, **d.model_dump(mode="json")}
        for name, res in suite.results.items()
        for d in res.decisions
    ]
    rebalances = [
        {"run_id": run_id, "strategy": name, **r.model_dump(mode="json")}
        for name, res in suite.results.items()
        for r in res.rebalances
    ]
    return {
        "tables/summary.json": (dump_json_bytes(summary), len(summary)),
        "tables/daily_returns.csv": (_csv(returns), len(returns)),
        "tables/decisions.json": (dump_json_bytes(decisions), len(decisions)),
        "tables/rebalances.json": (dump_json_bytes(rebalances), len(rebalances)),
    }


def build_backtest_manifest(
    run: ResearchRun,
    suite: SuiteResult,
    *,
    contract: ReturnExecutionContract,
    costs: CostModel,
    search_registry: Mapping[str, Any],
    created_at: datetime,
    split_plan: SplitPlan | None = None,
    fits: Sequence[FitRecord] = (),
) -> tuple[BacktestManifest, dict[str, bytes]]:
    if search_registry.get("registry_id", run.search_registry_id) != run.search_registry_id:
        raise ValueError("search registry does not match the run's search_registry_id")
    tables = _tables(run.run_id, suite)
    records = tuple(
        TableRecord(
            name=name.split("/")[-1].split(".")[0],
            file=name,
            rows=n,
            sha256="sha256:" + hashlib.sha256(data).hexdigest(),
        )
        for name, (data, n) in sorted(tables.items())
    )
    strategies = tuple(
        {
            "name": row.name,
            "kind": row.kind,
            "decisions": len(suite.results[row.name].decisions),
            "rebalances": row.n_rebalances,
            "gate_checks": len(suite.results[row.name].decisions),
            "max_input_time": max(
                (
                    d.gate.max_available_at.isoformat()
                    for d in suite.results[row.name].decisions
                    if d.gate.max_available_at is not None
                ),
                default=None,
            ),
        }
        for row in suite.rows
    )
    manifest = BacktestManifest(
        manifest_version=MANIFEST_VERSION,
        status="completed",
        run_id=run.run_id,
        run=run.model_dump(mode="json"),
        snapshot_id=run.snapshot_id,
        protocol={"protocol_id": run.protocol_id, "protocol_version": run.protocol_version},
        code_commit=run.code_commit,
        seed=run.seed,
        search_registry=dict(search_registry),
        split_plan=split_plan.to_record() if split_plan else None,
        model_fits=tuple(
            {"fit_id": f.fit_id, "cutoff": f.cutoff.isoformat(), "window": f.window} for f in fits
        ),
        execution_contract=contract_record(contract),
        costs=costs.record(),
        strategies=strategies,
        tables=records,
        created_at=created_at,
    )
    files = {name: data for name, (data, _) in tables.items()}
    files["manifest.json"] = dump_json_bytes(manifest.model_dump(mode="json"))
    return manifest, files


def write_backtest(
    registry: ArtifactRegistry,
    run: ResearchRun,
    suite: SuiteResult,
    **kwargs: Any,
) -> tuple[BacktestManifest, ArtifactRecord]:
    manifest, files = build_backtest_manifest(run, suite, **kwargs)
    record = registry.register(
        ArtifactKind.BACKTEST,
        run.run_id,
        files,
        created_at=manifest.created_at,
        run_id=run.run_id,
        snapshot_id=run.snapshot_id,
        metadata={"manifest_hash": manifest.manifest_hash, "status": manifest.status},
    )
    return manifest, record
