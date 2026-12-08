"""Historical decision audit trail (task 8.8).

For any stored rebalance decision, :func:`audit_record` assembles - **only from the run's stored
artifacts** - everything the decision depended on:

* the decision itself (signal session, decision / execution time, method, target weights, gate
  summary) from the backtest ``decisions.json``;
* realized pre- / post-trade weights and turnover from ``rebalances.json``;
* the execution contract and cost model from the backtest manifest;
* every gate input recorded for that decision (panel ``decision_inputs``: source, feature,
  ``available_at``, precision, snapshot / vintage id, age at decision);
* the macro feature snapshot stored for the last decision time at or before it (panel
  ``macro_snapshot``: values, availability, precision, ages, stale flags);
* the latest expectations / surprises released before it (panel ``releases``);
* the aligned contemporaneous regime at that time (panel ``regimes``; ex-post rows never used);
* the per-asset signal decomposition.

The record is keyed by ``(run_id, strategy, decision_time)``; :func:`audit_hash` of the record is
stable, so the same key always reproduces the same audit.  Any input with ``available_at`` after
the decision time is reported as a violation.

:func:`record_inputs` wraps a strategy during the research run to capture the gate inputs of each
decision for the ``decision_inputs`` panel (the simulator itself only stores the gate summary).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from typing import Any

from macrosignal.backtest.simulator import DecisionContext, StrategyDecision
from macrosignal.domain.manifest import stable_hash

INPUT_PANEL = "decision_inputs"


class AuditError(LookupError):
    pass


def record_inputs(
    strategy: Callable[[DecisionContext], StrategyDecision],
    name: str,
    log: list[dict[str, Any]],
    snapshot_ids: Mapping[str, str] | None = None,
) -> Callable[[DecisionContext], StrategyDecision]:
    """Wrap ``strategy`` so each decision's gate inputs are appended to ``log``."""
    snaps = dict(snapshot_ids or {})

    def wrapped(ctx: DecisionContext) -> StrategyDecision:
        dec = strategy(ctx)
        for g in dec.inputs:
            log.append(
                {
                    "strategy": name,
                    "decision_time": ctx.decision_time.isoformat(),
                    "source": g.source,
                    "feature": g.feature,
                    "available_at": g.available_at.isoformat(),
                    "precision": g.precision,
                    "snapshot_id": snaps.get(g.feature) or snaps.get(g.source),
                    "note": g.note,
                    "age_at_decision_hours": (ctx.decision_time - g.available_at).total_seconds()
                    / 3600.0,
                }
            )
        return dec

    return wrapped


def decision_index(decisions: Sequence[dict[str, Any]]) -> list[tuple[str, str]]:
    return sorted({(d["strategy"], d["decision_time"]) for d in decisions})


def _latest_snapshot(rows: Sequence[dict[str, Any]], t: datetime) -> list[dict[str, Any]]:
    times = sorted({r["as_of"] for r in rows if datetime.fromisoformat(r["as_of"]) <= t})
    if not times:
        return []
    return [r for r in rows if r["as_of"] == times[-1]]


def _latest_releases(rows: Sequence[dict[str, Any]], t: datetime) -> list[dict[str, Any]]:
    latest: dict[tuple[str, str], dict[str, Any]] = {}
    for r in sorted(rows, key=lambda r: r["release_at"]):
        if datetime.fromisoformat(r["release_at"]) <= t:
            latest[(r["release_family"], r["label"])] = r
    return [latest[k] for k in sorted(latest)]


def _regime(rows: Sequence[dict[str, Any]], t: datetime) -> dict[str, Any] | None:
    live = [r for r in rows if not r["ex_post"] and datetime.fromisoformat(r["as_of"]) <= t]
    return max(live, key=lambda r: r["as_of"]) if live else None


def audit_record(run: Any, strategy: str, decision_time: str) -> dict[str, Any]:
    decisions = run.backtest_table("decisions.json") or []
    match = [
        d for d in decisions if d["strategy"] == strategy and d["decision_time"] == decision_time
    ]
    if len(match) != 1:
        raise AuditError(f"no unique stored decision for {strategy} at {decision_time}")
    d = match[0]
    t = datetime.fromisoformat(decision_time)
    rebalances = run.backtest_table("rebalances.json") or []
    reb = [
        r
        for r in rebalances
        if r["strategy"] == strategy and r["execution_time"] == d["execution_time"]
    ]
    manifest = run.backtest_manifest or {}
    inputs = [
        r
        for r in run.panel(INPUT_PANEL)
        if r["strategy"] == strategy and r["decision_time"] == decision_time
    ]
    snapshot = _latest_snapshot(run.panel("macro_snapshot"), t)
    releases = _latest_releases(run.panel("releases"), t)
    regime = _regime(run.panel("regimes"), t)
    checked: list[tuple[str, str]] = [
        (f"input {r['feature']}", r["available_at"]) for r in inputs
    ] + [(f"feature {r['feature']}", r["available_at"]) for r in snapshot]
    checked += [
        (f"expectation {r['release_id']}", r["expectation_available_at"])
        for r in releases
        if r.get("expectation_available_at")
    ]
    checked += [
        (f"actual {r['release_id']}", r["actual_available_at"])
        for r in releases
        if r.get("actual_available_at")
    ]
    violations = [name for name, at in checked if datetime.fromisoformat(at) > t]
    record = {
        "key": {"run_id": run.run_id, "strategy": strategy, "decision_time": decision_time},
        "decision": {
            k: d[k]
            for k in (
                "signal_session",
                "decision_time",
                "execution_session",
                "execution_time",
                "method",
                "target",
                "gate",
            )
        },
        "rebalance": reb[0] if reb else None,
        "execution_policy": manifest.get("execution_contract"),
        "costs": manifest.get("costs"),
        "inputs": inputs,
        "macro_snapshot": snapshot,
        "expectations": releases,
        "regime": regime,
        "signals": d.get("info", {}).get("decomposition", []),
        "violations": violations,
    }
    return record


def audit_hash(record: Mapping[str, Any]) -> str:
    return stable_hash(dict(record))


def render(ui: Any, run: Any) -> None:
    ui.subheader("Historical decision audit trail")
    decisions = run.backtest_table("decisions.json") or []
    if not decisions:
        ui.info("This run has no stored backtest decisions.")
        return
    index = decision_index(decisions)
    strategy = ui.selectbox("Strategy", sorted({s for s, _ in index}))
    times = [t for s, t in index if s == strategy]
    decision_time = ui.selectbox("Decision time", times, index=len(times) - 1)
    rec = audit_record(run, strategy, decision_time)
    ui.caption(
        f"Reproduce with run id {run.run_id}, strategy {strategy}, decision time {decision_time}; "
        f"audit hash {audit_hash(rec)}."
    )
    if rec["violations"]:
        ui.error(f"Availability violations: {', '.join(rec['violations'])}")
    else:
        ui.success("Every recorded input was available at the decision time.")
    ui.markdown("#### Decision")
    ui.json(rec["decision"])
    for title, key in (
        ("Recorded gate inputs", "inputs"),
        ("Macro features known at decision time", "macro_snapshot"),
        ("Latest expectations and surprises", "expectations"),
        ("Signals", "signals"),
    ):
        ui.markdown(f"#### {title}")
        if rec[key]:
            ui.dataframe(rec[key])
        else:
            ui.caption("None stored for this decision.")
    ui.markdown("#### Aligned regime")
    ui.json(rec["regime"] or {})
    ui.markdown("#### Realized weights")
    ui.json(rec["rebalance"] or {})
    ui.markdown("#### Execution policy and costs")
    ui.json({"execution_contract": rec["execution_policy"], "costs": rec["costs"]})
