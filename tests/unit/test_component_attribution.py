"""Signal component attribution (Task 7.4)."""

from __future__ import annotations

import pytest

from fakes_eval import market, suite
from macrosignal.evaluation.component_attribution import (
    ablation_deltas,
    component_attribution,
)

S = suite().results
RET = market().returns()


def test_contributions_add_up_and_are_reproducible() -> None:
    att = component_attribution(S["signal_full"], RET)
    assert att.method == "score_share"
    for s in att.sessions:
        assert sum(s.contributions.values()) == pytest.approx(s.gross_return, abs=1e-12)
    assert sum(att.totals.values()) == pytest.approx(sum(s.gross_return for s in att.sessions))
    assert component_attribution(S["signal_full"], RET) == att


def test_single_component_runs_attribute_to_that_component() -> None:
    so = component_attribution(S["surprise_only"], RET)
    assert so.totals["regime"] == 0 and so.totals["trend"] == 0
    assert so.totals["surprise"] != 0
    ro = component_attribution(S["regime_only"], RET)
    assert ro.totals["surprise"] == 0 and ro.totals["trend"] == 0


def test_ablation_comparison() -> None:
    deltas = ablation_deltas(
        S["signal_full"], {k: S[k] for k in ("no_regime", "no_surprise", "no_trend")}
    )
    assert [d.removed for d in deltas] == ["regime", "surprise", "trend"]
    for d in deltas:
        assert d.delta_gross == pytest.approx(d.final_nav_gross_full - d.final_nav_gross_ablation)
        assert set(d.delta_net) == {"base", "stressed"}


def test_non_signal_strategy_rejected() -> None:
    with pytest.raises(ValueError, match="decomposition"):
        component_attribution(S["static"], RET)
