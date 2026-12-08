"""Task 8.5: regime timeline, alignment and transition view."""

from __future__ import annotations

from pathlib import Path

import pytest

from fakes_dashboard import app_test, write_run
from fakes_regime import FEATURES, synthetic_frame
from macrosignal.dashboard import regime_view as rv
from macrosignal.regimes.alignment import align_states, apply_alignment, bootstrap_canonical
from macrosignal.regimes.diagnostics import regime_diagnostics
from macrosignal.regimes.hmm import HmmConfig, fit_hmm

FRAME, _ = synthetic_frame(n=120, seed=3)
CUTOFF = FRAME.decision_times[79]
FIT = fit_hmm(FRAME, HmmConfig(features=FEATURES, n_states=2, seed=3), CUTOFF, "hmm_a")
CANON = bootstrap_canonical("hmm_a", FEATURES, FIT.means_original, FIT.means_std, FIT.scaler.scales)
ALIGN = align_states("hmm_a", FIT.means_original, CANON)
LIVE = apply_alignment(FIT.filtered_states(FRAME, start=FRAME.decision_times[80]), ALIGN)
SMOOTH = FIT.smoothed_diagnostics(FRAME)[:5]


def test_live_rows_are_canonical_and_ex_post_separated() -> None:
    rows = rv.regime_rows([*LIVE, *SMOOTH])
    live = rv.live(rows)
    assert len(live) == len(LIVE)
    assert all(r["canonical_state"] in CANON.descriptors for r in live)
    assert any(k.startswith("p_") for k in live[0])
    xp = rv.ex_post(rows)
    assert len(xp) == 5 and all(r["probability_type"] == "smoothed" for r in xp)


def test_unaligned_live_state_is_refused() -> None:
    raw = FIT.filtered_states(FRAME, start=FRAME.decision_times[80])
    with pytest.raises(rv.RegimePanelError):
        rv.regime_rows(raw[:1])


def test_mislabelled_smoothed_row_is_refused() -> None:
    row = rv.regime_rows(SMOOTH[:1])[0]
    with pytest.raises(rv.RegimePanelError):
        rv.live([dict(row, ex_post=False)])


def test_refit_mapping_and_transitions() -> None:
    refits = rv.refit_rows([ALIGN])
    assert {r["raw_state_id"] for r in refits} == {0, 1}
    assert {r["canonical_state_id"] for r in refits} == set(CANON.descriptors)
    weak = rv.weak_refits([dict(refits[0], alignment_confidence=0.1)])
    assert len(weak) == 1
    diag = regime_diagnostics(LIVE, [ALIGN])
    panels = rv.diagnostic_panels(diag)
    m = rv.transition_matrix(panels[rv.TRANSITION_PANEL])
    for row in m.values():
        assert sum(row.values()) == pytest.approx(1.0)


def test_page_renders_ex_post_label(tmp_path: Path) -> None:
    diag = regime_diagnostics(LIVE, [ALIGN])
    panels = {
        rv.PANEL: rv.regime_rows([*LIVE, *SMOOTH]),
        rv.REFIT_PANEL: rv.refit_rows([ALIGN]),
        **rv.diagnostic_panels(diag),
    }
    write_run(tmp_path, panels, with_backtest=False)
    at = app_test(tmp_path, "Regimes")
    assert not at.exception
    assert any(rv.EX_POST_LABEL in e.value for e in at.error)
