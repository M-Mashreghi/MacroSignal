"""Macro snapshot and ragged-edge freshness dashboard (task 8.2).

Panel ``macro_snapshot``: one row per (decision time, feature) cell of the run's stored
point-in-time :class:`~macrosignal.features.frame.AsOfFeatureFrame`, with value, availability
timestamp and precision, reference period, age since availability, age since reference period and
stale flag.

The page shows the snapshot **as stored for the selected as-of decision time**.  A date between
stored decision times resolves to the last stored decision time at or before it (never a later
one), and there is no code path that reads current / revised data: the only source is the run
bundle.  Every displayed cell is re-checked against ``available_at <= as_of``.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from macrosignal.features.frame import AsOfFeatureFrame

PANEL = "macro_snapshot"


class SnapshotChronologyError(RuntimeError):
    pass


def macro_snapshot_rows(frame: AsOfFeatureFrame) -> list[dict[str, Any]]:
    """Serialize every stored PIT cell for the dashboard bundle."""
    rows = []
    for c in sorted(frame.cells, key=lambda c: (c.as_of, c.feature_name)):
        rows.append(
            {
                "as_of": c.as_of.isoformat(),
                "feature": c.feature_name,
                "kind": c.kind.value,
                "value": c.value,
                "available_at": c.available_at.isoformat(),
                "availability_precision": str(c.availability_precision),
                "reference_start": c.reference_start.isoformat() if c.reference_start else None,
                "reference_end": c.reference_end.isoformat() if c.reference_end else None,
                "age_since_available_days": c.age_since_available.total_seconds() / 86400.0,
                "age_since_reference_days": c.age_since_reference_days,
                "stale": c.stale,
                "updated_since_previous": c.updated_since_previous,
            }
        )
    return rows


def as_of_options(rows: Sequence[dict[str, Any]]) -> list[datetime]:
    return sorted({datetime.fromisoformat(r["as_of"]) for r in rows})


def resolve_as_of(rows: Sequence[dict[str, Any]], requested: datetime) -> datetime | None:
    """Last stored decision time at or before ``requested`` (never a later one)."""
    if requested.tzinfo is None:
        raise ValueError("requested as-of must be timezone-aware")
    eligible = [t for t in as_of_options(rows) if t <= requested]
    return eligible[-1] if eligible else None


def snapshot_at(rows: Sequence[dict[str, Any]], as_of: datetime) -> list[dict[str, Any]]:
    """Stored cells for exactly ``as_of``; raises if any cell was not yet available."""
    out = [r for r in rows if datetime.fromisoformat(r["as_of"]) == as_of]
    for r in out:
        if datetime.fromisoformat(r["available_at"]) > as_of:
            raise SnapshotChronologyError(
                f"{r['feature']} available_at {r['available_at']} is after as_of {as_of}"
            )
    return sorted(out, key=lambda r: r["feature"])


def freshness_summary(snapshot: Sequence[dict[str, Any]]) -> dict[str, Any]:
    ages = [r["age_since_available_days"] for r in snapshot]
    return {
        "n_features": len(snapshot),
        "n_stale": sum(bool(r["stale"]) for r in snapshot),
        "stale_features": [r["feature"] for r in snapshot if r["stale"]],
        "by_precision": dict(
            sorted(Counter(r["availability_precision"] for r in snapshot).items())
        ),
        "max_age_days": max(ages) if ages else None,
        "n_updated": sum(bool(r["updated_since_previous"]) for r in snapshot),
    }


def feature_history(rows: Sequence[dict[str, Any]], feature: str) -> list[dict[str, Any]]:
    return sorted(
        (
            {
                "as_of": r["as_of"],
                "value": r["value"],
                "age_since_available_days": r["age_since_available_days"],
                "stale": r["stale"],
            }
            for r in rows
            if r["feature"] == feature
        ),
        key=lambda r: r["as_of"],
    )


def render(ui: Any, run: Any) -> None:
    ui.subheader("Macro snapshot and ragged-edge freshness")
    rows = run.panel(PANEL)
    if not rows:
        ui.info("This run has no stored macro snapshot panel.")
        return
    options = as_of_options(rows)
    requested_date = ui.date_input(
        "As-of date",
        value=options[-1].date(),
        min_value=options[0].date(),
        max_value=options[-1].date(),
    )
    tz = options[-1].tzinfo
    requested = datetime.combine(requested_date, datetime.max.time(), tz)
    as_of = resolve_as_of(rows, requested)
    if as_of is None:
        ui.warning("No stored decision time on or before this date.")
        return
    ui.caption(
        f"Stored point-in-time snapshot for decision time {as_of.isoformat()} "
        "(values as known then; revised data are never substituted)."
    )
    snap = snapshot_at(rows, as_of)
    summary = freshness_summary(snap)
    cols = ui.columns(3)
    cols[0].metric("Features", summary["n_features"])
    cols[1].metric("Stale", summary["n_stale"])
    cols[2].metric("Updated since previous", summary["n_updated"])
    ui.write({"availability precision": summary["by_precision"]})
    ui.dataframe(snap)
    feature = ui.selectbox("Feature history", sorted({r["feature"] for r in rows}))
    hist = feature_history(rows, feature)
    ui.line_chart({"value": [h["value"] for h in hist]})
    ui.dataframe(hist)
