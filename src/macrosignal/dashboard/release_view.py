"""Release / expectation / surprise dashboard (task 8.3).

Panel ``releases``: one row per :class:`~macrosignal.surprises.engine.SurpriseRecord` with release
timestamp and stage, the initial actual and its availability, expectation type / provider / value /
availability, the raw difference and the record's provenance (series key, feature, units).

The page keeps the three comparison kinds apart and never relabels one as another:

=====================  ========================  ===========================================
label                  expectation type          shown as
=====================  ========================  ===========================================
``market_surprise``    ``consensus``             Market surprise (pre-release consensus)
``forecast_error``     ``model_forecast``        Model forecast error (NOT a market surprise)
``proxy_surprise``     ``proxy``                 Proxy surprise (explicit proxy)
=====================  ========================  ===========================================

A row whose label does not match its expectation type, or whose expectation became available at
or after the release, is refused (:class:`ReleasePanelError`).  Rows with status
``missing_expectation`` / ``missing_actual`` have no difference value and are listed in a
dedicated *missing / unmatched* table; nothing is imputed.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from macrosignal.surprises.engine import SurpriseRecord

PANEL = "releases"

KINDS: dict[str, tuple[str, str]] = {
    "market_surprise": ("consensus", "Market surprise (pre-release consensus)"),
    "forecast_error": ("model_forecast", "Model forecast error (not a market surprise)"),
    "proxy_surprise": ("proxy", "Proxy surprise (explicit proxy expectation)"),
}


class ReleasePanelError(ValueError):
    pass


def check_row(row: dict[str, Any]) -> dict[str, Any]:
    label = row["label"]
    if label not in KINDS:
        raise ReleasePanelError(f"unknown comparison label {label!r}")
    if row["expectation_type"] != KINDS[label][0]:
        raise ReleasePanelError(
            f"{row['release_id']}: label {label} requires expectation type {KINDS[label][0]}, "
            f"got {row['expectation_type']}"
        )
    exp_at = row.get("expectation_available_at")
    if exp_at and datetime.fromisoformat(exp_at) >= datetime.fromisoformat(row["release_at"]):
        raise ReleasePanelError(f"{row['release_id']}: expectation is not pre-release")
    if row["status"] != "computed" and row.get("raw_surprise") is not None:
        raise ReleasePanelError(f"{row['release_id']}: missing record carries a surprise value")
    return row


def release_rows(records: Sequence[SurpriseRecord]) -> list[dict[str, Any]]:
    rows = []
    for r in sorted(records, key=lambda r: (r.release_at, r.release_id, r.mode.value)):
        row = r.model_dump(mode="json")
        row["comparison"] = KINDS.get(r.label, ("", r.label))[1]
        rows.append(check_row(row))
    return rows


def by_kind(rows: Sequence[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {k: [] for k in KINDS}
    for r in rows:
        out[check_row(r)["label"]].append(r)
    return out


def missing(rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r for r in rows if r["status"] != "computed"]


def summary(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    return {
        "n_records": len(rows),
        "by_label": dict(sorted(Counter(r["label"] for r in rows).items())),
        "by_status": dict(sorted(Counter(r["status"] for r in rows).items())),
        "families": sorted({r["release_family"] for r in rows}),
        "n_missing": len(missing(rows)),
    }


def filter_rows(
    rows: Sequence[dict[str, Any]], families: Sequence[str] | None = None
) -> list[dict[str, Any]]:
    return [r for r in rows if not families or r["release_family"] in families]


COLUMNS = (
    "release_id",
    "release_family",
    "release_at",
    "actual_stage",
    "actual",
    "actual_available_at",
    "expectation_type",
    "expectation_provider",
    "expected",
    "expectation_available_at",
    "raw_surprise",
    "units",
    "series_key",
    "feature_name",
    "status",
)


def render(ui: Any, run: Any) -> None:
    ui.subheader("Releases, expectations and surprises")
    rows = run.panel(PANEL)
    if not rows:
        ui.info("This run has no stored release / surprise panel.")
        return
    s = summary(rows)
    fams = ui.multiselect("Release family", s["families"], default=s["families"])
    rows = filter_rows(rows, fams)
    ui.write(summary(rows))
    for label, group in by_kind(rows).items():
        title = KINDS[label][1]
        ui.markdown(f"#### {title}")
        if label == "forecast_error":
            ui.caption(
                "Model forecast created before the release; this is not a consensus surprise."
            )
        if not group:
            ui.caption("No records of this kind in the run.")
            continue
        ui.dataframe([{c: r.get(c) for c in COLUMNS} for r in group])
    miss = missing(rows)
    ui.markdown("#### Missing / unmatched expectations")
    if miss:
        ui.warning(f"{len(miss)} record(s) have no valid expectation or actual; no value imputed.")
        ui.dataframe([{c: r.get(c) for c in COLUMNS} for r in miss])
    else:
        ui.caption("Every record has a matched expectation.")
