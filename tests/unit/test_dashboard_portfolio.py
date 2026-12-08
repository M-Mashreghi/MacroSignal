"""Task 8.7: portfolio / backtest / drawdown view."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fakes_dashboard import app_test, small_suite, write_run
from fakes_eval import market
from macrosignal.dashboard import portfolio_view as pv


def test_daily_rows_have_gross_net_costs_weights() -> None:
    suite = small_suite()
    rows = pv.portfolio_daily_rows(suite)
    sig = [r for r in rows if r["strategy"] == "signal_full"]
    res = suite.results["signal_full"]
    assert len(sig) == len(res.returns)
    last = sig[-1]
    assert last["nav_gross"] == pytest.approx(list(res.nav(None).values())[-1])
    assert last["nav_net_base"] == pytest.approx(list(res.nav("base").values())[-1])
    assert all(r["drawdown_net_base"] <= 0 for r in sig)
    reb = [r for r in sig if r["rebalanced"]]
    assert reb and any(r["cost_base"] > 0 for r in reb)
    assert any(k.startswith("w_") for k in reb[0])
    assert sum(r["cost_stressed"] for r in sig) > sum(r["cost_base"] for r in sig)


def test_universe_changes_recorded() -> None:
    m = market()
    rows = pv.universe_rows(m.universe, m.sessions)
    assert len(rows) >= 2  # GLD listing changes the universe
    assert "GLD" in rows[1]["added"]
    assert "GLD" in rows[0]["excluded"]


def test_summary_requires_gross_and_net() -> None:
    summary = [r.model_dump(mode="json") for r in small_suite().rows]
    table = pv.summary_table(summary)
    assert all("final_nav_gross" in r and "final_nav_net_base" in r for r in table)
    assert {r["kind"] for r in table} >= {"benchmark"}
    with pytest.raises(pv.PortfolioPanelError):
        pv.summary_table([dict(summary[0], final_nav_net={})])


def test_page_renders_with_backtest(tmp_path: Path) -> None:
    m = market()
    panels = {
        pv.DAILY_PANEL: pv.portfolio_daily_rows(small_suite()),
        pv.UNIVERSE_PANEL: pv.universe_rows(m.universe, m.sessions),
    }
    reg, run = write_run(tmp_path, panels)
    decisions = json.loads(reg.read_files(run.run_id)["tables/decisions.json"])
    assert pv.score_rows(decisions, "signal_full")
    assert pv.decision_rows(decisions, "signal_full")
    at = app_test(tmp_path, "Portfolio & backtest")
    assert not at.exception
    md = " ".join(x.value for x in at.markdown)
    assert "Gross and net results" in md and "Tradable-universe changes" in md
