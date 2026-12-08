"""Dashboard bundle: the immutable per-run artifact the dashboard reads (task 8.1).

Research code writes a bundle once, after a run completes; the dashboard only reads it.  A bundle
is registered in the :class:`~macrosignal.artifacts.ArtifactRegistry` as a ``report`` artifact
with id ``<run_id>.dashboard`` and holds::

    run.json              the ResearchRun manifest (run id, snapshot id, configs and hashes)
    bundle.json           bundle manifest: panel names, row counts, per-panel hashes
    panels/<name>.json    list of JSON rows for one dashboard panel

Panels are plain row lists produced by deterministic research code (macro snapshot, releases,
regimes, event studies, ...).  Every row carries ``run_id`` so a row can never be shown under the
wrong run.  Panel schemas are checked by the dashboard page that renders them.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from pydantic import AwareDatetime, BaseModel, ConfigDict

from macrosignal.artifacts import ArtifactKind, ArtifactRecord, ArtifactRegistry
from macrosignal.domain.manifest import ResearchRun, canonical_json, stable_hash

BUNDLE_VERSION = "1"
_PANEL = re.compile(r"^[a-z][a-z0-9_]*$")


class BundleError(ValueError):
    pass


class PanelRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    rows: int
    sha256: str


class BundleManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: str
    run_id: str
    snapshot_id: str
    run_manifest_hash: str
    panels: tuple[PanelRecord, ...]
    created_at: AwareDatetime
    notes: dict[str, str] = {}

    def panel_names(self) -> list[str]:
        return [p.name for p in self.panels]


def bundle_id(run_id: str) -> str:
    return f"{run_id}.dashboard"


def _bytes(value: Any) -> bytes:
    return (canonical_json(value) + "\n").encode("utf-8")


def build_bundle_files(
    run: ResearchRun,
    panels: Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    created_at: datetime,
    notes: Mapping[str, str] | None = None,
) -> tuple[BundleManifest, dict[str, bytes]]:
    files: dict[str, bytes] = {"run.json": _bytes(run.model_dump(mode="json"))}
    records: list[PanelRecord] = []
    for name in sorted(panels):
        if not _PANEL.match(name):
            raise BundleError(f"invalid panel name {name!r}")
        rows = []
        for r in panels[name]:
            if r.get("run_id", run.run_id) != run.run_id:
                raise BundleError(f"panel {name} contains a row from run {r.get('run_id')}")
            rows.append({"run_id": run.run_id, **dict(r)})
        data = _bytes(rows)
        files[f"panels/{name}.json"] = data
        records.append(PanelRecord(name=name, rows=len(rows), sha256=stable_hash(rows)))
    manifest = BundleManifest(
        version=BUNDLE_VERSION,
        run_id=run.run_id,
        snapshot_id=run.snapshot_id,
        run_manifest_hash=run.manifest_hash,
        panels=tuple(records),
        created_at=created_at,
        notes=dict(notes or {}),
    )
    files["bundle.json"] = _bytes(manifest.model_dump(mode="json"))
    return manifest, files


def write_dashboard_bundle(
    registry: ArtifactRegistry,
    run: ResearchRun,
    panels: Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    created_at: datetime,
    notes: Mapping[str, str] | None = None,
) -> tuple[BundleManifest, ArtifactRecord]:
    manifest, files = build_bundle_files(run, panels, created_at=created_at, notes=notes)
    record = registry.register(
        ArtifactKind.REPORT,
        bundle_id(run.run_id),
        files,
        created_at=created_at,
        run_id=run.run_id,
        snapshot_id=run.snapshot_id,
        metadata={"bundle_version": BUNDLE_VERSION, "panels": manifest.panel_names()},
    )
    return manifest, record
