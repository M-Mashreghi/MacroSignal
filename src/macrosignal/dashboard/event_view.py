"""Cross-asset event study dashboard (task 8.6).

Panels (all computed by research code when the run is built; the page only filters them):

* ``event_meta`` - one row: market-data frequency (``daily`` / ``intraday``), price convention,
  CI level, minimum sample, bootstrap draws and seed;
* ``event_windows`` - one row per (release, asset, window) with event timestamp and precision,
  release family / stage, surprise z, surprise bucket, regime, contamination flag, window status,
  sessions and return;
* ``event_stats`` - :func:`~macrosignal.event_study.statistics.event_study` group statistics per
  asset and window, grouped by release family, surprise bucket and regime (sample size,
  contaminated-excluded count, mean, median, std, bootstrap CI, small-sample flag).

The page filters by release family, surprise bucket, regime, asset and window.  Intraday views are
blocked unless ``event_meta`` declares intraday market data; a daily run can never show
minute-level reactions.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from macrosignal.event_study.daily_windows import EventWindowReturn
from macrosignal.event_study.statistics import (
    EventResponse,
    EventStudySettings,
    SurpriseBuckets,
    event_study,
)

META_PANEL = "event_meta"
WINDOW_PANEL = "event_windows"
STATS_PANEL = "event_stats"
INTRADAY_PANEL = "event_intraday"
GROUP_BY = ("release_family", "surprise_bucket", "regime")


class EventPanelError(ValueError):
    pass


def meta_row(
    *, frequency: str, price_convention: str, settings: EventStudySettings
) -> dict[str, Any]:
    if frequency not in ("daily", "intraday"):
        raise EventPanelError(f"unknown market-data frequency {frequency!r}")
    return {
        "market_data_frequency": frequency,
        "price_convention": price_convention,
        "ci_level": settings.ci_level,
        "min_sample": settings.min_sample,
        "n_bootstrap": settings.n_bootstrap,
        "seed": settings.seed,
        "exclude_contaminated": settings.exclude_contaminated,
    }


def window_rows(
    windows: Sequence[EventWindowReturn],
    events: Mapping[str, Mapping[str, Any]],
    buckets: SurpriseBuckets | None = None,
) -> list[dict[str, Any]]:
    """``events[release_id]`` holds release_family, event_time, event_time_precision,
    release_stage, surprise_z, regime and contaminated."""
    b = buckets or SurpriseBuckets()
    rows = []
    for w in sorted(windows, key=lambda w: (w.release_id, w.asset_id, w.window.value)):
        if w.frequency != "daily":
            raise EventPanelError("daily window panel received non-daily rows")
        ev = events.get(w.release_id)
        if ev is None:
            raise EventPanelError(f"no event metadata for {w.release_id}")
        rows.append(
            {
                "release_id": w.release_id,
                "release_family": ev["release_family"],
                "event_time": str(ev["event_time"]),
                "event_time_precision": ev["event_time_precision"],
                "release_stage": ev.get("release_stage"),
                "surprise_z": ev.get("surprise_z"),
                "surprise_bucket": b.bucket(ev.get("surprise_z")),
                "regime": ev.get("regime") or "unknown",
                "contaminated": bool(ev.get("contaminated", False)),
                "asset_id": w.asset_id,
                "window": w.window.value,
                "price_field": str(w.price_field),
                "status": w.status.value,
                "start_session": w.start_session.isoformat() if w.start_session else None,
                "end_session": w.end_session.isoformat() if w.end_session else None,
                "simple_return": w.simple_return,
            }
        )
    return rows


def stats_rows(
    rows: Sequence[dict[str, Any]], settings: EventStudySettings | None = None
) -> list[dict[str, Any]]:
    """Group statistics per (asset, window) over every grouping subset used by the filters."""
    base = settings or EventStudySettings()
    out: list[dict[str, Any]] = []
    cells = sorted({(r["asset_id"], r["window"]) for r in rows})
    for asset, window in cells:
        responses = [
            EventResponse(
                release_id=r["release_id"],
                release_family=r["release_family"],
                window_return=r["simple_return"],
                surprise_z=r["surprise_z"],
                regime=r["regime"],
                contaminated=r["contaminated"],
            )
            for r in rows
            if r["asset_id"] == asset and r["window"] == window and r["status"] == "ok"
        ]
        if not responses:
            continue
        s = base.model_copy(update={"group_by": GROUP_BY})
        for g in event_study(responses, s):
            out.append(
                {"asset_id": asset, "window": window, **g.key, **g.model_dump(exclude={"key"})}
            )
    return out


def intraday_allowed(meta: Sequence[dict[str, Any]]) -> bool:
    return bool(meta) and meta[0]["market_data_frequency"] == "intraday"


def filter_rows(rows: Sequence[dict[str, Any]], **selected: Sequence[str]) -> list[dict[str, Any]]:
    return [r for r in rows if all(not vals or r.get(k) in vals for k, vals in selected.items())]


def render(ui: Any, run: Any) -> None:
    ui.subheader("Cross-asset event study")
    meta = run.panel(META_PANEL)
    windows = run.panel(WINDOW_PANEL)
    stats = run.panel(STATS_PANEL)
    if not windows:
        ui.info("This run has no stored event-study panels.")
        return
    if meta:
        ui.caption(
            f"Market data: {meta[0]['market_data_frequency']}; price convention: "
            f"{meta[0]['price_convention']}; {meta[0]['ci_level']:.0%} bootstrap CI "
            f"({meta[0]['n_bootstrap']} draws, seed {meta[0]['seed']}); groups with fewer than "
            f"{meta[0]['min_sample']} events are flagged small-sample."
        )

    def pick(label: str, key: str) -> list[str]:
        opts = sorted({str(r[key]) for r in windows})
        chosen: list[str] = ui.multiselect(label, opts, default=opts)
        return chosen

    sel = {
        "release_family": pick("Release family", "release_family"),
        "surprise_bucket": pick("Surprise bucket", "surprise_bucket"),
        "regime": pick("Regime", "regime"),
        "asset_id": pick("Asset", "asset_id"),
        "window": pick("Event window", "window"),
    }
    st_rows = filter_rows(stats, **sel)
    ui.markdown("#### Group statistics")
    ui.dataframe(st_rows)
    small = [r for r in st_rows if r.get("small_sample")]
    if small:
        ui.warning(f"{len(small)} group(s) are below the minimum sample; no CI is reported.")
    ev = filter_rows(windows, **sel)
    contaminated = sum(r["contaminated"] for r in ev)
    ui.markdown(f"#### Events ({len(ev)} rows, {contaminated} flagged as overlapping/contaminated)")
    ui.dataframe(ev)
    ui.markdown("#### Intraday reactions")
    if intraday_allowed(meta):
        ui.dataframe(run.panel(INTRADAY_PANEL))
    else:
        ui.info("Intraday views are blocked: this run contains daily market data only.")
