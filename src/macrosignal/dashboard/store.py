"""Read-only access to completed runs for the dashboard (task 8.1).

:class:`RunStore` lists runs from the artifact registry and loads their immutable artifacts.  It
never writes, never fetches external data and never recomputes research: everything shown comes
from files whose content hash matches the registry.  An artifact that fails verification is
reported with ``integrity_ok=False`` and its content is refused.
"""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime
from functools import cached_property
from typing import Any

from pydantic import BaseModel, ConfigDict

from macrosignal.artifacts import (
    ArtifactKind,
    ArtifactNotFoundError,
    ArtifactRecord,
    ArtifactRegistry,
)
from macrosignal.dashboard.bundle import BundleManifest, bundle_id
from macrosignal.domain.manifest import ResearchRun


class RunIntegrityError(RuntimeError):
    pass


class ArtifactStatus(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    artifact_id: str
    kind: str
    content_hash: str
    integrity_ok: bool
    created_at: datetime


class RunSummary(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    run_id: str
    snapshot_id: str | None
    created_at: datetime
    artifacts: tuple[ArtifactStatus, ...]
    has_backtest: bool
    has_bundle: bool

    @property
    def integrity_ok(self) -> bool:
        return all(a.integrity_ok for a in self.artifacts)


class LoadedRun:
    """Immutable view of one run's verified artifacts."""

    def __init__(self, store: RunStore, summary: RunSummary) -> None:
        self._store = store
        self.summary = summary
        self._parsed: dict[str, Any] = {}

    @property
    def run_id(self) -> str:
        return self.summary.run_id

    def _files(self, artifact_id: str) -> dict[str, bytes]:
        status = {a.artifact_id: a for a in self.summary.artifacts}.get(artifact_id)
        if status is None:
            raise ArtifactNotFoundError(artifact_id)
        if not status.integrity_ok:
            raise RunIntegrityError(f"artifact {artifact_id} failed hash verification")
        return self._store.registry.read_files(artifact_id)

    @cached_property
    def bundle_files(self) -> dict[str, bytes]:
        if not self.summary.has_bundle:
            return {}
        return self._files(bundle_id(self.run_id))

    @cached_property
    def backtest_files(self) -> dict[str, bytes]:
        if not self.summary.has_backtest:
            return {}
        return self._files(self.run_id)

    @cached_property
    def run(self) -> ResearchRun | None:
        if "run.json" in self.bundle_files:
            return ResearchRun.model_validate_json(self.bundle_files["run.json"])
        if "manifest.json" in self.backtest_files:
            data = json.loads(self.backtest_files["manifest.json"])
            return ResearchRun.model_validate(data["run"])
        return None

    @cached_property
    def bundle(self) -> BundleManifest | None:
        raw = self.bundle_files.get("bundle.json")
        return BundleManifest.model_validate_json(raw) if raw else None

    @cached_property
    def backtest_manifest(self) -> dict[str, Any] | None:
        raw = self.backtest_files.get("manifest.json")
        return json.loads(raw) if raw else None

    def panel_names(self) -> list[str]:
        return self.bundle.panel_names() if self.bundle else []

    def panel(self, name: str) -> list[dict[str, Any]]:
        """Parsed panel rows (cached; callers must treat them as read-only)."""
        key = f"panel:{name}"
        if key not in self._parsed:
            self._parsed[key] = self._load_panel(name)
        rows: list[dict[str, Any]] = self._parsed[key]
        return rows

    def _load_panel(self, name: str) -> list[dict[str, Any]]:
        raw = self.bundle_files.get(f"panels/{name}.json")
        if raw is None:
            return []
        rows: list[dict[str, Any]] = json.loads(raw)
        if any(r.get("run_id") != self.run_id for r in rows):
            raise RunIntegrityError(f"panel {name} contains rows from another run")
        return rows

    def backtest_table(self, name: str) -> Any:
        """Parsed backtest table (cached; callers must treat it as read-only)."""
        key = f"table:{name}"
        if key not in self._parsed:
            self._parsed[key] = self._load_table(name)
        return self._parsed[key]

    def _load_table(self, name: str) -> Any:
        raw = self.backtest_files.get(f"tables/{name}")
        if raw is None:
            return None
        if name.endswith(".json"):
            return json.loads(raw)
        return raw.decode("utf-8")

    def metadata(self) -> dict[str, Any]:
        run = self.run
        return {
            "run_id": self.run_id,
            "snapshot_id": self.summary.snapshot_id,
            "integrity_ok": self.summary.integrity_ok,
            "protocol": f"{run.protocol_id} v{run.protocol_version}" if run else None,
            "code_commit": run.code_commit if run else None,
            "seed": run.seed if run else None,
            "search_registry_id": run.search_registry_id if run else None,
            "config_hashes": {k: v.sha256 for k, v in sorted(run.configs.items())} if run else {},
            "panels": self.panel_names(),
            "artifacts": [a.model_dump(mode="json") for a in self.summary.artifacts],
        }


class RunStore:
    """List and load completed runs from an artifact registry (read-only)."""

    RUN_KINDS = (ArtifactKind.BACKTEST, ArtifactKind.REPORT)

    def __init__(self, registry: ArtifactRegistry) -> None:
        self.registry = registry

    def _status(self, rec: ArtifactRecord) -> ArtifactStatus:
        return ArtifactStatus(
            artifact_id=rec.artifact_id,
            kind=rec.kind.value,
            content_hash=rec.content_hash,
            integrity_ok=self.registry.verify(rec.artifact_id),
            created_at=rec.created_at,
        )

    def list_runs(self) -> list[RunSummary]:
        if not self.registry.registry_path.exists():
            return []
        by_run: dict[str, list[ArtifactRecord]] = defaultdict(list)
        for rec in self.registry.records():
            if rec.run_id and rec.kind in self.RUN_KINDS:
                by_run[rec.run_id].append(rec)
        out = []
        for run_id, recs in by_run.items():
            ids = {r.artifact_id for r in recs}
            out.append(
                RunSummary(
                    run_id=run_id,
                    snapshot_id=next((r.snapshot_id for r in recs if r.snapshot_id), None),
                    created_at=max(r.created_at for r in recs),
                    artifacts=tuple(
                        self._status(r) for r in sorted(recs, key=lambda r: r.artifact_id)
                    ),
                    has_backtest=run_id in ids,
                    has_bundle=bundle_id(run_id) in ids,
                )
            )
        return sorted(out, key=lambda s: (s.created_at, s.run_id), reverse=True)

    def load(self, run_id: str) -> LoadedRun:
        for s in self.list_runs():
            if s.run_id == run_id:
                return LoadedRun(self, s)
        raise ArtifactNotFoundError(run_id)
