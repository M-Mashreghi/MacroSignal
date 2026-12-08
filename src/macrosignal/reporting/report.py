"""Reproducible research report builder (task 7.12).

:func:`build_report` turns already-computed, deterministic research outputs into a report
directory::

    <out_dir>/report.md          human-readable report
    <out_dir>/report.json        metadata: run / snapshot / config / search ids, source provenance,
                                 table and figure hashes, report hash
    <out_dir>/tables/<name>.csv  every table
    <out_dir>/figures/<name>.svg every figure (dependency-free SVG)

Rules enforced:

* Every core section (data integrity, PIT methodology, regimes, event studies, backtests,
  robustness, selection bias, null results, limitations) is present.  A section without content
  must carry an explicit ``skipped`` reason - silence is not allowed.
* Null, negative and inconclusive findings are collected automatically into the *Null and negative
  results* section; they cannot be filtered out by the caller.
* A table that reports a Sharpe ratio requires a
  :class:`~macrosignal.evaluation.selection_bias.SelectionDisclosure`; the disclosure text is
  printed in the *Selection bias* section (best performance is never shown without search
  context).
* The PIT methodology section states the availability rule and lists every PIT/chronology check
  passed to the builder; a failed check blocks the report.
* Output is deterministic: identical inputs give byte-identical files and the same report hash.

The builder never computes statistics itself; it only lays out results produced by the
deterministic evaluation modules.
"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Mapping, Sequence
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from macrosignal.domain.manifest import ResearchRun, canonical_json, stable_hash
from macrosignal.evaluation.selection_bias import SelectionDisclosure
from macrosignal.reporting.svg import line_chart

REPORT_VERSION = "1"

PIT_RULE = (
    "At every simulated decision time t, every input satisfies max(available_at) <= t. "
    "Macro values come from point-in-time vintages with explicit availability precision; "
    "date-only availability is never upgraded to an exact timestamp without a documented release "
    "calendar mapping. Scalers, PCA and regime models are fitted on training history only; HMM "
    "states are filtered (smoothed probabilities are ex-post diagnostics only) and every refit is "
    "aligned to canonical state identities. Execution happens strictly after the decision under "
    "an explicit execution preset; costs, turnover and the cash return are explicit."
)


class ReportSection(StrEnum):
    DATA_INTEGRITY = "data_integrity"
    PIT_METHODOLOGY = "pit_methodology"
    REGIMES = "regimes"
    EVENT_STUDIES = "event_studies"
    BACKTESTS = "backtests"
    ROBUSTNESS = "robustness"
    SELECTION_BIAS = "selection_bias"
    NULL_RESULTS = "null_results"
    LIMITATIONS = "limitations"


TITLES = {
    ReportSection.DATA_INTEGRITY: "Data integrity and provenance",
    ReportSection.PIT_METHODOLOGY: "Point-in-time methodology",
    ReportSection.REGIMES: "Regimes",
    ReportSection.EVENT_STUDIES: "Event studies",
    ReportSection.BACKTESTS: "Backtests",
    ReportSection.ROBUSTNESS: "Robustness",
    ReportSection.SELECTION_BIAS: "Selection bias and search breadth",
    ReportSection.NULL_RESULTS: "Null and negative results",
    ReportSection.LIMITATIONS: "Limitations",
}

#: Sections whose content comes from caller tables / figures / findings.
CONTENT_SECTIONS = (
    ReportSection.DATA_INTEGRITY,
    ReportSection.REGIMES,
    ReportSection.EVENT_STUDIES,
    ReportSection.BACKTESTS,
    ReportSection.ROBUSTNESS,
)


class ReportError(ValueError):
    pass


class ReportTable(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(pattern=r"^[a-z0-9][a-z0-9_]*$")
    section: ReportSection
    title: str
    columns: tuple[str, ...] = Field(min_length=1)
    rows: tuple[dict[str, Any], ...]
    note: str = ""

    def to_csv(self) -> str:
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=list(self.columns), lineterminator="\n")
        w.writeheader()
        for r in self.rows:
            w.writerow({c: _cell(r.get(c)) for c in self.columns})
        return buf.getvalue()


class ReportFigure(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(pattern=r"^[a-z0-9][a-z0-9_]*$")
    section: ReportSection
    title: str
    y_label: str = ""
    series: dict[str, tuple[tuple[str, float], ...]]
    note: str = ""


class Finding(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    section: ReportSection
    title: str
    outcome: Literal["positive", "negative", "null", "inconclusive"]
    statement: str
    estimate: float | None = None
    ci_low: float | None = None
    ci_high: float | None = None
    n: int | None = None


class SourceProvenance(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    source: str
    series_id: str
    snapshot_id: str
    availability_precision: str
    retrieved_at: AwareDatetime | None = None
    license_note: str = ""


class PitCheck(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    passed: bool
    detail: str = ""


class ReportInputs(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, arbitrary_types_allowed=True)

    title: str
    run: ResearchRun
    created_at: AwareDatetime
    sources: tuple[SourceProvenance, ...] = Field(min_length=1)
    pit_checks: tuple[PitCheck, ...] = Field(min_length=1)
    tables: tuple[ReportTable, ...] = ()
    figures: tuple[ReportFigure, ...] = ()
    findings: tuple[Finding, ...] = ()
    limitations: tuple[str, ...] = Field(min_length=1)
    skipped: dict[ReportSection, str] = Field(default_factory=dict)
    selection: SelectionDisclosure | None = None
    search_registry_hash: str | None = None
    extra_metadata: dict[str, Any] = Field(default_factory=dict)


class ReportManifest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: str
    report_hash: str
    out_dir: str
    files: dict[str, str]
    metadata: dict[str, Any]


def _cell(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, float):
        return f"{v:.6g}"
    return str(v)


def _md_table(t: ReportTable) -> list[str]:
    lines = [
        "| " + " | ".join(t.columns) + " |",
        "|" + "|".join("---" for _ in t.columns) + "|",
    ]
    for r in t.rows:
        lines.append("| " + " | ".join(_cell(r.get(c)).replace("|", "/") for c in t.columns) + " |")
    if not t.rows:
        blanks = ["(no rows)"] + [""] * (len(t.columns) - 1)
        lines.append("| " + " | ".join(blanks) + " |")
    return lines


def _finding_line(f: Finding) -> str:
    bits = [f"**{f.title}** ({f.outcome}): {f.statement}"]
    if f.estimate is not None:
        est = f"estimate {f.estimate:.4g}"
        if f.ci_low is not None and f.ci_high is not None:
            est += f", CI [{f.ci_low:.4g}, {f.ci_high:.4g}]"
        bits.append(est)
    if f.n is not None:
        bits.append(f"n={f.n}")
    return "- " + "; ".join(bits)


def _validate(inp: ReportInputs) -> None:
    failed = [c.name for c in inp.pit_checks if not c.passed]
    if failed:
        raise ReportError(f"PIT / chronology checks failed: {failed}; the report is blocked")
    names = [t.name for t in inp.tables] + [f.name for f in inp.figures]
    if len(names) != len(set(names)):
        raise ReportError("table / figure names must be unique")
    for sec in CONTENT_SECTIONS:
        has = (
            any(t.section is sec for t in inp.tables)
            or any(f.section is sec for f in inp.figures)
            or any(f.section is sec for f in inp.findings)
        )
        if not has and sec not in inp.skipped:
            raise ReportError(f"section {sec.value} has no content and no skipped reason")
        if has and sec in inp.skipped:
            raise ReportError(f"section {sec.value} has content but is marked skipped")
    shows_sharpe = any("sharpe" in c.lower() for t in inp.tables for c in t.columns)
    if shows_sharpe and inp.selection is None:
        raise ReportError("a Sharpe ratio is reported without a selection-bias disclosure")
    if (
        inp.selection is not None
        and inp.selection.summary.registry_id != inp.run.search_registry_id
    ):
        raise ReportError("selection disclosure registry does not match the run's search registry")


def build_report(inputs: ReportInputs, out_dir: Path | str) -> ReportManifest:
    _validate(inputs)
    out = Path(out_dir)
    (out / "tables").mkdir(parents=True, exist_ok=True)
    (out / "figures").mkdir(parents=True, exist_ok=True)
    files: dict[str, str] = {}

    def write(rel: str, text: str) -> None:
        (out / rel).write_text(text, encoding="utf-8")
        files[rel] = stable_hash(text)

    for t in inputs.tables:
        write(f"tables/{t.name}.csv", t.to_csv())
    for f in inputs.figures:
        write(
            f"figures/{f.name}.svg",
            line_chart(f.title, {k: list(v) for k, v in f.series.items()}, y_label=f.y_label),
        )

    run = inputs.run
    md: list[str] = [
        f"# {inputs.title}",
        "",
        f"- Run id: `{run.run_id}`",
        f"- Snapshot id: `{run.snapshot_id}`",
        f"- Protocol: `{run.protocol_id}` v{run.protocol_version}",
        f"- Code commit: `{run.code_commit}`",
        f"- Search registry: `{run.search_registry_id}`",
        f"- Report created: {inputs.created_at.isoformat()}",
        "",
    ]
    for sec in ReportSection:
        md += [f"## {TITLES[sec]}", ""]
        if sec is ReportSection.DATA_INTEGRITY:
            md += ["Sources (every input is traceable to a raw snapshot):", ""]
            md += _md_table(
                ReportTable(
                    name="sources",
                    section=sec,
                    title="sources",
                    columns=(
                        "source",
                        "series_id",
                        "snapshot_id",
                        "availability_precision",
                        "retrieved_at",
                        "license_note",
                    ),
                    rows=tuple(s.model_dump(mode="json") for s in inputs.sources),
                )
            )
            md.append("")
        if sec is ReportSection.PIT_METHODOLOGY:
            md += [PIT_RULE, ""]
            md += ["| check | passed | detail |", "|---|---|---|"]
            md += [f"| {c.name} | {c.passed} | {c.detail} |" for c in inputs.pit_checks]
            md.append("")
            continue
        if sec is ReportSection.SELECTION_BIAS:
            if inputs.selection is None:
                md += [inputs.skipped.get(sec, "No variant search was run for this report."), ""]
            else:
                md += [f"- {line}" for line in inputs.selection.lines]
                md += [f"- **Warning:** {w}" for w in inputs.selection.warnings]
                md.append("")
            continue
        if sec is ReportSection.NULL_RESULTS:
            nulls = [f for f in inputs.findings if f.outcome != "positive"]
            if nulls:
                md += [_finding_line(f) + f" _(section: {f.section.value})_" for f in nulls]
            else:
                md.append("No null, negative or inconclusive findings were recorded.")
            md.append("")
            continue
        if sec is ReportSection.LIMITATIONS:
            md += [f"- {lim}" for lim in inputs.limitations]
            md.append("")
            continue
        if sec in inputs.skipped:
            md += [f"_Not run: {inputs.skipped[sec]}_", ""]
            continue
        for t in (t for t in inputs.tables if t.section is sec):
            md += [f"### {t.title}", ""] + _md_table(t)
            if t.note:
                md += ["", t.note]
            md += ["", f"_Table file: tables/{t.name}.csv_", ""]
        for f in (f for f in inputs.figures if f.section is sec):
            md += [f"### {f.title}", "", f"![{f.title}](figures/{f.name}.svg)", ""]
            if f.note:
                md += [f.note, ""]
        findings = [f for f in inputs.findings if f.section is sec]
        if findings:
            md += ["Findings:", ""] + [_finding_line(f) for f in findings] + [""]

    write("report.md", "\n".join(md).rstrip() + "\n")

    metadata: dict[str, Any] = {
        "version": REPORT_VERSION,
        "title": inputs.title,
        "created_at": inputs.created_at.isoformat(),
        "run_id": run.run_id,
        "run_manifest_hash": run.manifest_hash,
        "snapshot_id": run.snapshot_id,
        "protocol": {"id": run.protocol_id, "version": run.protocol_version},
        "code_commit": run.code_commit,
        "seed": run.seed,
        "config_hashes": {k: v.sha256 for k, v in sorted(run.configs.items())},
        "search_registry_id": run.search_registry_id,
        "search_registry_hash": inputs.search_registry_hash,
        "search_summary": (
            inputs.selection.summary.model_dump(mode="json") if inputs.selection else None
        ),
        "sources": [s.model_dump(mode="json") for s in inputs.sources],
        "pit_checks": [c.model_dump(mode="json") for c in inputs.pit_checks],
        "skipped_sections": {k.value: v for k, v in sorted(inputs.skipped.items())},
        "findings": {
            o: sum(f.outcome == o for f in inputs.findings)
            for o in ("positive", "negative", "null", "inconclusive")
        },
        "files": dict(sorted(files.items())),
        "extra": inputs.extra_metadata,
    }
    report_hash = stable_hash(metadata)
    metadata["report_hash"] = report_hash
    (out / "report.json").write_text(canonical_json(metadata) + "\n", encoding="utf-8")
    return ReportManifest(
        version=REPORT_VERSION,
        report_hash=report_hash,
        out_dir=str(out),
        files=dict(sorted(files.items())),
        metadata=metadata,
    )


def metrics_table(
    name: str,
    section: ReportSection,
    title: str,
    rows: Mapping[str, Mapping[str, Any]],
    columns: Sequence[str],
    *,
    note: str = "",
) -> ReportTable:
    """Convenience: ``{label: metrics-dict}`` -> table with a leading ``name`` column."""
    return ReportTable(
        name=name,
        section=section,
        title=title,
        columns=("name", *columns),
        rows=tuple({"name": k, **{c: v.get(c) for c in columns}} for k, v in rows.items()),
        note=note,
    )


def load_report_metadata(out_dir: Path | str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((Path(out_dir) / "report.json").read_text(encoding="utf-8"))
    return data


__all__ = [
    "Finding",
    "PitCheck",
    "ReportError",
    "ReportFigure",
    "ReportInputs",
    "ReportManifest",
    "ReportSection",
    "ReportTable",
    "SourceProvenance",
    "build_report",
    "load_report_metadata",
    "metrics_table",
]
