"""Portfolio / backtest / drawdown dashboard (task 8.7).

Sources:

* the run's immutable **backtest artifact** (task 6.12): ``summary.json`` (one row per suite member,
  benchmarks included, with gross and per-scenario net NAV, turnover and total cost) and
  ``decisions.json`` (decision / execution times, target weights, per-asset score decomposition);
* dashboard panel ``portfolio_daily`` (:func:`portfolio_daily_rows`): per strategy and session the
  gross and per-scenario net return, cost, traded notional, realized end-of-session weights
  (``w_<asset>``), gross / net NAV and drawdown;
* dashboard panel ``universe`` (:func:`universe_rows`): the tradable universe on each date it
  changes, with excluded assets and reasons.

Gross and net results are always displayed together; the page never shows a net-only or
gross-only performance table.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from datetime import date
from typing import Any

from macrosignal.backtest.ablation import SuiteResult
from macrosignal.backtest.simulator import SimulationResult
from macrosignal.portfolio.universe import TradableUniverse

DAILY_PANEL = "portfolio_daily"
UNIVERSE_PANEL = "universe"


class PortfolioPanelError(ValueError):
    pass


def _drawdowns(navs: Sequence[float]) -> list[float]:
    peak, out = 0.0, []
    for v in navs:
        peak = max(peak, v)
        out.append(v / peak - 1.0)
    return out


def strategy_daily_rows(name: str, result: SimulationResult) -> list[dict[str, Any]]:
    scenarios = sorted(result.returns[0].net_returns) if result.returns else []
    daily = {d.session: d for d in result.daily}
    nav_g = list(result.nav(None).values())
    nav_n = {s: list(result.nav(s).values()) for s in scenarios}
    dd_g = _drawdowns(nav_g)
    dd_n = {s: _drawdowns(v) for s, v in nav_n.items()}
    rows = []
    for i, p in enumerate(result.returns):
        d = daily.get(p.session)
        row: dict[str, Any] = {
            "strategy": name,
            "session": p.session.isoformat(),
            "gross": p.gross_return,
            "traded_notional": p.traded_notional,
            "rebalanced": bool(d.rebalanced) if d else False,
            "nav_gross": nav_g[i],
            "drawdown_gross": dd_g[i],
        }
        for s in scenarios:
            row[f"net_{s}"] = p.net_returns[s]
            row[f"cost_{s}"] = p.costs.get(s, 0.0)
            row[f"nav_net_{s}"] = nav_n[s][i]
            row[f"drawdown_net_{s}"] = dd_n[s][i]
        if d:
            row.update({f"w_{a}": w for a, w in sorted(d.end_weights.items())})
        rows.append(row)
    return rows


def portfolio_daily_rows(suite: SuiteResult) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for name in sorted(suite.results):
        out.extend(strategy_daily_rows(name, suite.results[name]))
    return out


def universe_rows(
    universe: Callable[[date], TradableUniverse], sessions: Iterable[date]
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    prev: tuple[tuple[str, ...], tuple[tuple[str, str], ...]] | None = None
    for d in sessions:
        u = universe(d)
        key = (u.assets, tuple(sorted((a, r.value) for a, r in u.excluded.items())))
        if key != prev:
            rows.append(
                {
                    "date": d.isoformat(),
                    "assets": list(u.assets),
                    "excluded": {a: r.value for a, r in sorted(u.excluded.items())},
                    "added": sorted(set(u.assets) - set(prev[0])) if prev else list(u.assets),
                    "removed": sorted(set(prev[0]) - set(u.assets)) if prev else [],
                }
            )
            prev = key
    return rows


def summary_table(summary: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Gross and net side by side; refuses rows that lack either."""
    out = []
    for r in summary:
        if "final_nav_gross" not in r or not r.get("final_nav_net"):
            raise PortfolioPanelError(f"{r.get('name')}: gross and net results are both required")
        row = {
            "strategy": r["name"],
            "kind": r["kind"],
            "final_nav_gross": r["final_nav_gross"],
            **{f"final_nav_net_{k}": v for k, v in sorted(r["final_nav_net"].items())},
            **{f"total_cost_{k}": v for k, v in sorted(r["total_cost"].items())},
            "mean_turnover": r["mean_turnover"],
            "n_rebalances": r["n_rebalances"],
        }
        out.append(row)
    return out


def equity_curves(
    rows: Sequence[dict[str, Any]], strategies: Sequence[str], scenario: str
) -> dict[str, list[float]]:
    out: dict[str, list[float]] = {}
    for s in strategies:
        sub = [r for r in rows if r["strategy"] == s]
        out[f"{s} gross"] = [r["nav_gross"] for r in sub]
        out[f"{s} net {scenario}"] = [r[f"nav_net_{scenario}"] for r in sub]
    return out


def drawdowns(
    rows: Sequence[dict[str, Any]], strategies: Sequence[str], scenario: str
) -> dict[str, list[float]]:
    return {
        f"{s} net {scenario}": [r[f"drawdown_net_{scenario}"] for r in rows if r["strategy"] == s]
        for s in strategies
    }


def decision_rows(decisions: Sequence[dict[str, Any]], strategy: str) -> list[dict[str, Any]]:
    out = []
    for d in decisions:
        if d["strategy"] != strategy:
            continue
        out.append(
            {
                "decision_time": d["decision_time"],
                "execution_time": d["execution_time"],
                "method": d["method"],
                **{f"target_{a}": w for a, w in sorted(d["target"].items())},
            }
        )
    return out


def score_rows(decisions: Sequence[dict[str, Any]], strategy: str) -> list[dict[str, Any]]:
    out = []
    for d in decisions:
        if d["strategy"] != strategy:
            continue
        for row in d.get("info", {}).get("decomposition", []):
            out.append({"decision_time": d["decision_time"], **row})
    return out


def render(ui: Any, run: Any) -> None:
    ui.subheader("Portfolio, backtest and drawdowns")
    summary = run.backtest_table("summary.json")
    daily = run.panel(DAILY_PANEL)
    if not summary and not daily:
        ui.info("This run has no backtest artifact or portfolio panel.")
        return
    if summary:
        ui.markdown("#### Gross and net results (benchmarks included)")
        ui.dataframe(summary_table(summary))
    if daily:
        strategies = sorted({r["strategy"] for r in daily})
        scenarios = sorted(k[4:] for k in daily[0] if k.startswith("net_"))
        chosen = ui.multiselect("Strategies", strategies, default=strategies[:3])
        scenario = ui.selectbox("Cost scenario", scenarios)
        ui.markdown("#### Equity curve (gross and net)")
        ui.line_chart(equity_curves(daily, chosen, scenario))
        ui.markdown("#### Drawdown (net)")
        ui.line_chart(drawdowns(daily, chosen, scenario))
        one = ui.selectbox("Strategy detail", strategies)
        sub = [r for r in daily if r["strategy"] == one]
        ui.markdown("#### Realized weights, costs and turnover")
        ui.dataframe(
            [
                {
                    k: v
                    for k, v in r.items()
                    if k.startswith(("w_", "cost_")) or k in ("session", "traded_notional")
                }
                for r in sub
                if r["rebalanced"]
            ]
        )
        decisions = run.backtest_table("decisions.json") or []
        if decisions:
            ui.markdown("#### Target weights")
            ui.dataframe(decision_rows(decisions, one))
            scores = score_rows(decisions, one)
            if scores:
                ui.markdown("#### Asset scores")
                ui.dataframe(scores)
    uni = run.panel(UNIVERSE_PANEL)
    if uni:
        ui.markdown("#### Tradable-universe changes")
        ui.dataframe(uni)
