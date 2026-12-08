"""Regime timeline, state alignment and transition dashboard (task 8.5).

Panels:

* ``regimes`` - one row per stored :class:`~macrosignal.domain.regime.RegimeObservation`:
  decision time, fit id / cutoff, probability type, canonical state (hard label or argmax of the
  canonical probabilities), canonical probabilities (``p_<state>`` columns), alignment confidence
  and an ``ex_post`` flag for smoothed / diagnostic states;
* ``regime_refits`` - one row per raw→canonical state mapping of every refit's
  :class:`~macrosignal.regimes.alignment.AlignmentResult` (status, distance, confidence, ambiguity);
* ``regime_transitions`` / ``regime_states`` - the stored
  :class:`~macrosignal.regimes.diagnostics.RegimeDiagnostics` tables.

Live (contemporaneous) rows must carry canonical identities; an unaligned live row is refused, since
signals never use raw state numbers.  Smoothed probabilities appear only in a separate section
labelled *ex-post only*, never in the timeline.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Any

from macrosignal.domain.regime import FUTURE_INFORMED, RegimeObservation
from macrosignal.regimes.alignment import AlignmentResult
from macrosignal.regimes.diagnostics import RegimeDiagnostics

PANEL = "regimes"
REFIT_PANEL = "regime_refits"
TRANSITION_PANEL = "regime_transitions"
STATE_PANEL = "regime_states"
EX_POST_LABEL = "EX-POST ONLY: smoothed / future-informed, never used for decisions"


class RegimePanelError(ValueError):
    pass


def regime_rows(observations: Iterable[RegimeObservation]) -> list[dict[str, Any]]:
    rows = []
    for o in sorted(observations, key=lambda o: (o.as_of, o.fit_id, o.probability_type.value)):
        ex_post = o.diagnostic or o.probability_type in FUTURE_INFORMED
        probs = o.canonical_probabilities or {}
        state = o.canonical_state_id or (
            max(sorted(probs), key=lambda k: probs[k]) if probs else None
        )
        if not ex_post and state is None:
            raise RegimePanelError(
                f"live state at {o.as_of} from {o.fit_id} has no canonical identity"
            )
        row: dict[str, Any] = {
            "as_of": o.as_of.isoformat(),
            "fit_id": o.fit_id,
            "fit_cutoff": o.fit_cutoff.isoformat(),
            "probability_type": o.probability_type.value,
            "canonical_state": state,
            "alignment_confidence": o.alignment_confidence,
            "ex_post": ex_post,
        }
        row.update({f"p_{k}": v for k, v in sorted(probs.items())})
        rows.append(row)
    return rows


def refit_rows(alignments: Iterable[AlignmentResult]) -> list[dict[str, Any]]:
    rows = []
    for a in alignments:
        base = {
            "fit_id": a.fit_id,
            "prior_fit_id": a.prior_fit_id,
            "status": a.status.value,
            "detail": a.detail,
        }
        if not a.mappings:
            rows.append({**base, "raw_state_id": None, "canonical_state_id": None})
        for m in a.mappings:
            rows.append({**base, **m.model_dump(mode="json")})
    return rows


def diagnostic_panels(diag: RegimeDiagnostics) -> dict[str, list[dict[str, Any]]]:
    t = diag.report_tables()
    return {TRANSITION_PANEL: t["transitions"], STATE_PANEL: t["states"]}


def live(rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    out = [r for r in rows if not r["ex_post"]]
    for r in out:
        if r["probability_type"] == "smoothed":
            raise RegimePanelError("smoothed probabilities must be flagged ex-post")
        if datetime.fromisoformat(r["fit_cutoff"]) > datetime.fromisoformat(r["as_of"]):
            raise RegimePanelError(f"live state at {r['as_of']} uses a later fit cutoff")
    return out


def ex_post(rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r for r in rows if r["ex_post"]]


def transition_matrix(rows: Sequence[dict[str, Any]]) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {}
    for r in rows:
        out.setdefault(r["from"], {})[r["to"]] = r["probability"]
    return out


def weak_refits(rows: Sequence[dict[str, Any]], threshold: float = 0.3) -> list[dict[str, Any]]:
    return [
        r
        for r in rows
        if r["status"] != "ok"
        or r.get("ambiguous")
        or (r.get("alignment_confidence") is not None and r["alignment_confidence"] < threshold)
    ]


def render(ui: Any, run: Any) -> None:
    ui.subheader("Regime timeline, alignment and transitions")
    rows = run.panel(PANEL)
    if not rows:
        ui.info("This run has no stored regime panel.")
        return
    lv = live(rows)
    ui.markdown("#### Canonical regime timeline (contemporaneous states only)")
    states = sorted({r["canonical_state"] for r in lv if r["canonical_state"]})
    pcols = sorted({k for r in lv for k in r if k.startswith("p_")})
    if pcols:
        ui.line_chart({c[2:]: [r.get(c) for r in lv] for c in pcols})
    ui.dataframe(
        [
            {
                k: r.get(k)
                for k in (
                    "as_of",
                    "canonical_state",
                    "probability_type",
                    "fit_id",
                    "alignment_confidence",
                )
            }
            for r in lv
        ]
    )
    ui.write({"canonical states": states})
    trans = run.panel(TRANSITION_PANEL)
    if trans:
        ui.markdown("#### Empirical transition matrix")
        ui.dataframe([{"from": a, **row} for a, row in transition_matrix(trans).items()])
    st_rows = run.panel(STATE_PANEL)
    if st_rows:
        ui.markdown("#### State diagnostics")
        ui.dataframe(st_rows)
    refits = run.panel(REFIT_PANEL)
    if refits:
        ui.markdown("#### Raw-state to canonical mapping per refit")
        fit = ui.selectbox("Refit", sorted({r["fit_id"] for r in refits}))
        ui.dataframe([r for r in refits if r["fit_id"] == fit])
        weak = weak_refits(refits)
        if weak:
            ui.warning(f"{len(weak)} mapping(s) are ambiguous, low-confidence or not ok.")
    xp = ex_post(rows)
    if xp:
        ui.markdown("#### Smoothed probabilities")
        ui.error(EX_POST_LABEL)
        ui.dataframe(xp)
