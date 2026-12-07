"""Transaction cost & slippage model (Task 6.8)."""

from __future__ import annotations

from datetime import date

import pytest
from pydantic import ValidationError

from macrosignal.backtest.costs import CostModel, CostScenario, gross_and_net
from macrosignal.config.models import CostSpec

D1, D2, D3 = date(2026, 6, 1), date(2026, 6, 2), date(2026, 6, 3)


def test_scenario_rates_and_overrides() -> None:
    s = CostScenario(
        name="base",
        commission_bps=1,
        half_spread_bps=2,
        slippage_bps=2,
        asset_overrides_bps={"GLD": 10},
    )
    assert s.total_bps == 5 and s.rate("SPY") == pytest.approx(5e-4)
    costs = s.cost({"SPY": 0.5, "GLD": 0.2, "CASH": 0.7, "TLT": 0.0})
    assert costs == pytest.approx({"SPY": 2.5e-4, "GLD": 2e-4})
    with pytest.raises(ValueError, match="absolute"):
        s.cost({"SPY": -0.1})


def test_model_from_config_base_and_stressed() -> None:
    m = CostModel.from_config(CostSpec(base_bps=5, stressed_bps=15), slippage_share=0.4)
    assert m.names == ("base", "stressed")
    assert m.get("base").total_bps == pytest.approx(5)
    assert m.get("stressed").slippage_bps == pytest.approx(6)
    assert m.record()["scenarios"][0]["name"] == "base"
    with pytest.raises(ValidationError, match="base"):
        CostModel(scenarios=(CostScenario(name="base"),))
    with pytest.raises(ValidationError, match="below base"):
        CostModel(
            scenarios=(
                CostScenario(name="base", slippage_bps=5),
                CostScenario(name="stressed", slippage_bps=1),
            )
        )


def test_gross_and_net_series_are_separate() -> None:
    m = CostModel.from_config(CostSpec(base_bps=5, stressed_bps=15))
    gross = {D1: 0.01, D2: -0.002, D3: 0.003}
    traded = {D1: {"SPY": 1.0, "CASH": 1.0}, D3: {"SPY": 0.2, "TLT": 0.2}}
    pts = gross_and_net(gross, traded, m)
    assert [p.session for p in pts] == [D1, D2, D3]
    p1, p2, p3 = pts
    assert p1.gross_return == 0.01 and p1.traded_notional == pytest.approx(1.0)
    assert p1.net_returns == pytest.approx({"base": 0.01 - 5e-4, "stressed": 0.01 - 15e-4})
    assert p2.costs == {"base": 0.0, "stressed": 0.0} and p2.net_returns["base"] == -0.002
    assert p3.costs["stressed"] == pytest.approx(0.4 * 15e-4)
    # Zero-cost scenario reproduces gross exactly.
    zero = CostModel(scenarios=(CostScenario(name="base"), CostScenario(name="stressed")))
    assert all(p.net_returns["base"] == p.gross_return for p in gross_and_net(gross, traded, zero))
    with pytest.raises(ValueError, match="without a gross return"):
        gross_and_net({D1: 0.0}, {D2: {"SPY": 0.1}}, m)
