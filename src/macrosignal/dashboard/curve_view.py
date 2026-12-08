"""Yield curve and macro transformation dashboard (task 8.4).

Panels:

* ``yield_curve`` - for each stored decision time, the latest nominal and real Treasury curve
  points *knowable* at that time (observation date, tenor, yield, availability, precision, raw
  snapshot id);
* ``curve_features`` - curve-shape features (levels, spreads, slope, curvature, breakeven) per
  decision time with value, units, observation date, availability, precision, age, stale flag,
  inputs, feature version, and explicit missing rows with their reason;
* ``transformations`` - one definition row per derived macro feature: input series, transformation
  formula, units, seasonal adjustment, frequency, lag, feature version, availability precision.

Treasury curves are published after the ~3:30 PM ET quotation time and are stamped conservatively
at the end of the observation day (``inferred_eod``).  The page states that a curve observed on day
*D* is first usable on the next decision time after *D*'s close, flags every point / feature that is
late-day only, and refuses any row whose availability is after its decision time.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Any

from macrosignal.data.treasury import YieldCurveBatch
from macrosignal.features.curve_shape import CurveShapeSet
from macrosignal.features.transformations import TRANSFORMATIONS, TransformedValue

CURVE_PANEL = "yield_curve"
FEATURE_PANEL = "curve_features"
TRANSFORM_PANEL = "transformations"
LATE_DAY = "inferred_eod"


class CurvePanelError(RuntimeError):
    pass


def curve_rows(
    batches: Iterable[YieldCurveBatch], decision_times: Sequence[datetime]
) -> list[dict[str, Any]]:
    batches = list(batches)
    rows: list[dict[str, Any]] = []
    for t in sorted(decision_times):
        for batch in batches:
            usable = batch.available_at(t)
            if not usable:
                continue
            day = max(p.observation_date for p in usable)
            for p in sorted(
                (p for p in usable if p.observation_date == day), key=lambda p: p.tenor_months
            ):
                rows.append(
                    {
                        "as_of": t.isoformat(),
                        "curve": p.curve.value,
                        "observation_date": p.observation_date.isoformat(),
                        "tenor": p.tenor,
                        "tenor_months": p.tenor_months,
                        "yield_pct": p.yield_pct,
                        "available_at": p.availability.available_at.isoformat(),
                        "availability_precision": p.availability.precision.value,
                        "late_day_only": p.availability.precision.value == LATE_DAY,
                        "snapshot_id": p.snapshot_id,
                    }
                )
    return rows


def curve_feature_rows(
    sets: Iterable[CurveShapeSet], *, stale_after_days: float = 4.0
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for s in sorted(sets, key=lambda s: s.as_of):
        for name, f in sorted(s.features.items()):
            age = f.age_since_available.total_seconds() / 86400.0
            rows.append(
                {
                    "as_of": s.as_of.isoformat(),
                    "feature": name,
                    "value": f.value,
                    "units": f.units,
                    "observation_date": f.observation_date.isoformat(),
                    "available_at": f.available_at.isoformat(),
                    "availability_precision": f.availability_precision.value,
                    "late_day_only": f.availability_precision.value == LATE_DAY,
                    "age_since_available_days": age,
                    "stale": age > stale_after_days,
                    "inputs": ", ".join(f.inputs),
                    "input_snapshot_ids": ", ".join(f.input_snapshot_ids),
                    "feature_version": f.feature_version,
                    "missing_reason": None,
                }
            )
        for name, reason in sorted(s.missing.items()):
            rows.append(
                {
                    "as_of": s.as_of.isoformat(),
                    "feature": name,
                    "value": None,
                    "missing_reason": reason,
                }
            )
    return rows


def transformation_rows(values: Iterable[TransformedValue]) -> list[dict[str, Any]]:
    seen: dict[str, dict[str, Any]] = {}
    for v in values:
        spec = TRANSFORMATIONS[v.transformation]
        row = {
            "feature": v.feature_name,
            "input_series": f"{v.series_key} ({v.series_id})",
            "transformation": v.transformation,
            "formula": spec.description,
            "units": v.units,
            "seasonal_adjustment": v.seasonal_adjustment.value,
            "frequency": v.frequency.value,
            "lag_periods": spec.lag(v.frequency),
            "feature_version": v.feature_version,
            "availability_precision": v.availability_precision.value,
        }
        prev = seen.get(v.feature_name)
        if prev is not None and {k: prev[k] for k in row if k != "availability_precision"} != {
            k: row[k] for k in row if k != "availability_precision"
        }:
            raise CurvePanelError(f"feature {v.feature_name} mixes transformation definitions")
        seen.setdefault(v.feature_name, row)
    return [seen[k] for k in sorted(seen)]


def check_chronology(rows: Sequence[dict[str, Any]]) -> None:
    for r in rows:
        if r.get("available_at") and datetime.fromisoformat(
            r["available_at"]
        ) > datetime.fromisoformat(r["as_of"]):
            raise CurvePanelError(f"{r.get('feature') or r.get('tenor')} used before availability")


def at(rows: Sequence[dict[str, Any]], as_of: str) -> list[dict[str, Any]]:
    out = [r for r in rows if r["as_of"] == as_of]
    check_chronology(out)
    return out


def render(ui: Any, run: Any) -> None:
    ui.subheader("Yield curve and macro transformations")
    curve = run.panel(CURVE_PANEL)
    feats = run.panel(FEATURE_PANEL)
    trans = run.panel(TRANSFORM_PANEL)
    if not (curve or feats or trans):
        ui.info("This run has no stored curve or transformation panels.")
        return
    ui.caption(
        "Treasury curves are stamped at the end of their observation day (inferred_eod): a curve "
        "observed on day D is first used by the first decision after D's close, never the same day."
    )
    times = sorted({r["as_of"] for r in curve} | {r["as_of"] for r in feats})
    if times:
        chosen = ui.selectbox("Decision time", times, index=len(times) - 1)
        pts = at(curve, chosen)
        if pts:
            obs = sorted({p["observation_date"] for p in pts})
            ui.markdown(f"Curve observation date(s): {', '.join(obs)}")
            if any(p["late_day_only"] for p in pts):
                ui.warning("Curve points are late-day only (inferred end-of-day availability).")
            for curve_name in sorted({p["curve"] for p in pts}):
                sub = [p for p in pts if p["curve"] == curve_name]
                ui.markdown(f"**{curve_name} curve**")
                ui.line_chart({curve_name: [p["yield_pct"] for p in sub]})
                ui.dataframe(sub)
        fs = at(feats, chosen)
        if fs:
            ui.markdown("#### Curve features")
            ui.dataframe(fs)
            stale = [f["feature"] for f in fs if f.get("stale")]
            if stale:
                ui.warning(f"Stale curve features: {', '.join(stale)}")
    if trans:
        ui.markdown("#### Transformation definitions")
        ui.dataframe(trans)
