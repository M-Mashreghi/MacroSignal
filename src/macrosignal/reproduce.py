"""Clean-clone reproduction and chronology-leakage audit of the offline demo (task 8.10).

:func:`reproduce` runs the full free-research demo (:mod:`macrosignal.demo`) into an empty
workspace with the fixed placeholder code commit, then

* :func:`chronology_audit` re-checks the stored artifacts for leakage: every feature cell was
  available at its decision time; every live regime state uses a fit cutoff at or before its
  decision time and none is smoothed; every expectation precedes its release; every recorded gate
  input precedes its decision; every decision executes after it was taken; and the full decision
  audit trail (task 8.8) of every rebalance reports no violation;
* :func:`fingerprint` reduces the run to stable, rounded numbers (artifact row counts, regime
  occupancy, final NAVs, costs, report finding counts, selected variant).

``python -m macrosignal.reproduce --check tests/regression/fixtures/demo_reproduction.json``
fails (exit 1) on any leakage or on fingerprint drift; ``--write`` records a new fixture version
and refuses to change an existing one (bump :data:`DEMO_FIXTURE_VERSION` for intended changes).
No API keys or network access are needed.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

from macrosignal.artifacts import ArtifactRegistry
from macrosignal.dashboard import audit_view
from macrosignal.dashboard.store import RunStore
from macrosignal.demo import ZERO_COMMIT, DemoConfig, run_demo

DEMO_FIXTURE_VERSION = 1
DECIMALS = 6


def _r(x: float | None) -> float | None:
    return None if x is None else round(float(x), DECIMALS)


def _t(value: str) -> datetime:
    return datetime.fromisoformat(value)


def chronology_audit(registry: ArtifactRegistry, run_id: str) -> list[str]:
    """Return every chronology violation found in the stored run artifacts."""
    run = RunStore(registry).load(run_id)
    problems: list[str] = []
    if not run.summary.integrity_ok:
        return ["artifact integrity check failed; tampered content is not audited"]
    for c in run.panel("macro_snapshot"):
        if _t(c["available_at"]) > _t(c["as_of"]):
            problems.append(f"feature {c['feature']} used before availability at {c['as_of']}")
    for r in run.panel("regimes"):
        if r["ex_post"]:
            continue
        if r["probability_type"] == "smoothed":
            problems.append(f"smoothed regime used live at {r['as_of']}")
        if _t(r["fit_cutoff"]) > _t(r["as_of"]):
            problems.append(f"regime at {r['as_of']} uses a later fit cutoff")
    for r in run.panel("releases"):
        exp = r.get("expectation_available_at")
        if exp and _t(exp) >= _t(r["release_at"]):
            problems.append(f"expectation for {r['release_id']} is not pre-release")
    for g in run.panel("decision_inputs"):
        if _t(g["available_at"]) > _t(g["decision_time"]):
            problems.append(f"gate input {g['feature']} after decision {g['decision_time']}")
    decisions = run.backtest_table("decisions.json") or []
    for d in decisions:
        if _t(d["execution_time"]) <= _t(d["decision_time"]):
            problems.append(
                f"{d['strategy']} executes at or before its decision {d['decision_time']}"
            )
        gate_max = d["gate"].get("max_available_at")
        if gate_max and _t(gate_max) > _t(d["decision_time"]):
            problems.append(f"{d['strategy']} gate input after decision {d['decision_time']}")
    for strategy, t in audit_view.decision_index(decisions):
        v = audit_view.audit_record(run, strategy, t)["violations"]
        if v:
            problems.append(f"audit {strategy} {t}: {', '.join(v)}")
    return problems


def fingerprint(registry: ArtifactRegistry, run_id: str) -> dict[str, Any]:
    run = RunStore(registry).load(run_id)
    summary = run.backtest_table("summary.json") or []
    report = json.loads(registry.read_files(f"{run_id}.report")["report.json"])
    states = {r["state"]: _r(r["occupancy"]) for r in run.panel("regime_states")}
    return {
        "run_id": run_id,
        "panels": {name: len(run.panel(name)) for name in run.panel_names()},
        "regime_occupancy": dict(sorted(states.items())),
        "regime_refits": sorted({r["status"] for r in run.panel("regime_refits")}),
        "strategies": {
            r["name"]: {
                "final_nav_gross": _r(r["final_nav_gross"]),
                "final_nav_net": {k: _r(v) for k, v in sorted(r["final_nav_net"].items())},
                "total_cost": {k: _r(v) for k, v in sorted(r["total_cost"].items())},
                "n_rebalances": r["n_rebalances"],
            }
            for r in summary
        },
        "findings": report["findings"],
        "selected_variant": (report.get("search_summary") or {}).get("selected"),
        "n_variants": (report.get("search_summary") or {}).get("n_variants"),
    }


def reproduce(workdir: Path | None = None, seed: int = 11) -> tuple[dict[str, Any], list[str]]:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(workdir) if workdir else Path(tmp)
        registry = ArtifactRegistry(root / "data", root / "reports")
        out = run_demo(DemoConfig(seed=seed, code_commit=ZERO_COMMIT), registry)
        return fingerprint(registry, out["run_id"]), chronology_audit(registry, out["run_id"])


def _diff(a: Any, b: Any, path: str = "") -> list[str]:
    if isinstance(a, dict) and isinstance(b, dict):
        out: list[str] = []
        for k in sorted(set(a) | set(b)):
            out += _diff(a.get(k), b.get(k), f"{path}.{k}" if path else str(k))
        return out
    return [] if a == b else [f"{path}: expected {a!r}, got {b!r}"]


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--check", type=Path, help="fixture to compare against")
    g.add_argument("--write", type=Path, help="fixture to record the current version into")
    args = p.parse_args(argv)
    current, problems = reproduce()
    for msg in problems:
        print(f"LEAKAGE: {msg}", file=sys.stderr)
    key = str(DEMO_FIXTURE_VERSION)
    if args.write:
        data = (
            json.loads(args.write.read_text("utf-8")) if args.write.exists() else {"versions": {}}
        )
        stored = data["versions"].get(key)
        if stored is not None and stored != current:
            print("refusing to change an existing fixture version; bump DEMO_FIXTURE_VERSION")
            return 1
        data["versions"][key] = current
        args.write.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", "utf-8")
        print(f"wrote fixture version {key}")
        return 1 if problems else 0
    expected = json.loads(args.check.read_text("utf-8"))["versions"].get(key)
    if expected is None:
        print(f"fixture has no version {key}", file=sys.stderr)
        return 1
    drift = _diff(expected, current)
    for line in drift:
        print(f"DRIFT: {line}", file=sys.stderr)
    if problems or drift:
        return 1
    print(f"OK: clean-clone reproduction matches fixture version {key}; no chronology leakage")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
