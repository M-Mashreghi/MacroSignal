"""Constrained mean-variance optimizer and unified weight validator (Task 5.13)."""

from __future__ import annotations

import math
from datetime import date, datetime
from zoneinfo import ZoneInfo

import numpy as np
import pytest

from macrosignal.domain import CashReturnSpec
from macrosignal.portfolio.allocation import (
    StaticAllocationSpec,
    TargetWeights,
    equal_weight,
    static_allocation,
)
from macrosignal.portfolio.long_flat import LongFlatSettings, long_flat_weights
from macrosignal.portfolio.mean_variance import (
    ExpectedReturns,
    InputChronologyError,
    MeanVarianceSettings,
    mean_variance,
)
from macrosignal.portfolio.risk import CovarianceEstimate
from macrosignal.portfolio.risk_parity import risk_parity
from macrosignal.portfolio.universe import ExclusionReason, TradableUniverse
from macrosignal.portfolio.validator import (
    WeightConstraints,
    WeightValidationError,
    require_valid,
    turnover,
    validate_weights,
)
from macrosignal.portfolio.vol_target import VolTargetSettings, vol_target

NY = ZoneInfo("America/New_York")
CASH = CashReturnSpec(mode="zero")
SESSION = date(2026, 6, 1)
DECISION = datetime(2026, 6, 1, 9, 30, tzinfo=NY)
EST = CovarianceEstimate(
    fit_time=datetime(2026, 6, 1, 9, tzinfo=NY),
    rebalance_session=SESSION,
    method="ledoit_wolf",
    assets=("GLD", "SPY", "TLT"),
    excluded={},
    window_start=date(2025, 6, 2),
    window_end=date(2026, 5, 29),
    n_observations=250,
    periods_per_year=252,
    covariance=((0.0256, 0.002, 0.001), (0.002, 0.04, -0.006), (0.001, -0.006, 0.0225)),
)
U = TradableUniverse(date=SESSION, assets=("GLD", "SPY", "TLT"), excluded={})
MU = ExpectedReturns(
    created_at=datetime(2026, 6, 1, 8, tzinfo=NY),
    source="combined_score_v1",
    values={"GLD": 0.02, "SPY": 0.08, "TLT": 0.03},
)


def _tw(weights: dict[str, float], cash: float, session: date = SESSION) -> TargetWeights:
    return TargetWeights(
        session=session, method="test", weights=weights, cash_weight=cash, cash_policy=CASH
    )


# ---------------------------------------------------------------- validator


def test_valid_weights_pass() -> None:
    rep = validate_weights(_tw({"SPY": 0.5, "TLT": 0.3}, 0.2), U, WeightConstraints())
    assert rep.ok and rep.violations == () and rep.gross_exposure == pytest.approx(0.8)


@pytest.mark.parametrize(
    ("weights", "cash", "constraints", "check"),
    [
        ({"SPY": 0.7, "TLT": 0.3}, 0.0, WeightConstraints(max_weight=0.6), "upper_bound"),
        ({"SPY": 1.2, "TLT": -0.2}, 0.0, WeightConstraints(max_weight=2), "short"),
        (
            {"SPY": 0.9, "TLT": 0.6},
            -0.5,
            WeightConstraints(max_gross=1.2, allow_borrowing=True, min_cash=-1),
            "leverage",
        ),
        ({"SPY": 0.9, "TLT": 0.6}, -0.5, WeightConstraints(max_gross=2), "cash"),
        ({"SPY": 0.02, "TLT": 0.5}, 0.48, WeightConstraints(min_weight=0.05), "lower_bound"),
        ({"SPY": 0.6}, 0.4, WeightConstraints(min_cash=0.45), "cash"),
    ],
)
def test_constraint_violations(
    weights: dict[str, float], cash: float, constraints: WeightConstraints, check: str
) -> None:
    rep = validate_weights(_tw(weights, cash), U, constraints)
    assert not rep.ok and check in {x.check for x in rep.violations}


def test_sum_and_finite_checks_bypass_model_validation() -> None:
    bad_sum = _tw({"SPY": 0.5}, 0.5).model_copy(update={"cash_weight": 0.2})
    rep = validate_weights(bad_sum, U, WeightConstraints())
    assert [x.check for x in rep.violations] == ["sum"]
    nan = _tw({"SPY": 0.5}, 0.5).model_copy(update={"weights": {"SPY": math.nan}})
    assert "finite" in {x.check for x in validate_weights(nan, U, WeightConstraints()).violations}


def test_tradability_and_session() -> None:
    u = TradableUniverse(
        date=SESSION, assets=("SPY",), excluded={"GLD": ExclusionReason.BEFORE_INCEPTION}
    )
    rep = validate_weights(_tw({"SPY": 0.5, "GLD": 0.5}, 0.0), u, WeightConstraints())
    (v,) = rep.violations
    assert v.check == "tradability" and v.asset == "GLD" and "before_inception" in v.detail
    rep = validate_weights(_tw({"SPY": 1.0}, 0.0, date(2026, 6, 2)), u, WeightConstraints())
    assert [x.check for x in rep.violations] == ["session"]


def test_turnover() -> None:
    assert turnover({"SPY": 0.6, "TLT": 0.4}, {"SPY": 0.4, "GLD": 0.2}) == pytest.approx(0.4)
    rep = validate_weights(
        _tw({"SPY": 0.6, "TLT": 0.4}, 0.0),
        U,
        WeightConstraints(max_turnover=0.3),
        previous={"SPY": 0.4, "GLD": 0.2, "CASH": 0.4},
    )
    assert rep.turnover == pytest.approx(0.4) and [x.check for x in rep.violations] == ["turnover"]
    with pytest.raises(WeightValidationError, match=r"\[turnover\]"):
        require_valid(
            _tw({"SPY": 0.6, "TLT": 0.4}, 0.0),
            U,
            WeightConstraints(max_turnover=0.3),
            {"SPY": 0.4, "GLD": 0.2},
        )


def test_constraint_spec_rejects_inconsistent_policy() -> None:
    with pytest.raises(ValueError):
        WeightConstraints(min_weight=-0.1)
    with pytest.raises(ValueError):
        WeightConstraints(min_weight=0.5, max_weight=0.4)
    with pytest.raises(ValueError):
        WeightConstraints(min_cash=-0.5)


def test_every_portfolio_method_passes_the_unified_validator() -> None:
    lo = WeightConstraints()
    outputs = [
        equal_weight(U, CASH),
        static_allocation(
            U, StaticAllocationSpec(name="6040", weights={"SPY": 0.6, "TLT": 0.4}), CASH
        ),
        long_flat_weights({"SPY": 1.0, "TLT": 0.5, "GLD": -1.0}, U, LongFlatSettings(), CASH),
        vol_target(equal_weight(U, CASH), EST, VolTargetSettings(target_vol=0.08))[0],
        risk_parity(U, EST, CASH)[0],
        mean_variance(U, EST, MU, DECISION, CASH)[0],
    ]
    for tw in outputs:
        assert require_valid(tw, U, lo).ok, tw.method


# ----------------------------------------------------------- mean-variance


def test_unconstrained_interior_solution_matches_closed_form() -> None:
    s = MeanVarianceSettings(
        risk_aversion=20, constraints=WeightConstraints(max_weight=1, max_gross=1)
    )
    tw, rep = mean_variance(U, EST, MU, DECISION, CASH, s)
    closed = np.linalg.solve(20 * EST.matrix, np.array([0.02, 0.08, 0.03]))
    assert rep.converged and rep.fallback is None and rep.validation.ok
    assert sum(closed) < 1 and all(closed > 0)  # interior, so the constraints are slack
    got = np.array([tw.weights.get(a, 0.0) for a in EST.assets])
    assert got == pytest.approx(closed, abs=1e-5)
    assert tw.cash_weight == pytest.approx(1 - closed.sum(), abs=1e-5)
    assert rep.ex_ante_vol > 0 and rep.ex_ante_return > 0


def test_bounds_and_long_only_are_enforced() -> None:
    mu = MU.model_copy(update={"values": {"GLD": -0.05, "SPY": 0.5, "TLT": 0.03}})
    tw, rep = mean_variance(U, EST, mu, DECISION, CASH)
    assert rep.converged and rep.validation.ok
    assert tw.weights["SPY"] == pytest.approx(0.6, abs=1e-6)  # capped at max_weight
    assert "GLD" not in tw.weights  # negative view does not create a short
    assert all(w >= 0 for w in tw.weights.values())


def test_turnover_constraint_and_determinism() -> None:
    prev = {"SPY": 0.2, "TLT": 0.4, "GLD": 0.4}
    s = MeanVarianceSettings(constraints=WeightConstraints(max_weight=0.6, max_turnover=0.1))
    mu = MU.model_copy(update={"values": {"GLD": -0.05, "SPY": 0.5, "TLT": 0.03}})
    tw, rep = mean_variance(U, EST, mu, DECISION, CASH, s, previous=prev)
    assert rep.validation.ok and rep.validation.turnover is not None
    assert rep.validation.turnover <= 0.1 + 1e-6
    tw2, _ = mean_variance(U, EST, mu, DECISION, CASH, s, previous=prev)
    assert tw2 == tw


def test_future_inputs_are_refused() -> None:
    late = MU.model_copy(update={"created_at": datetime(2026, 6, 1, 16, tzinfo=NY)})
    with pytest.raises(InputChronologyError, match="after decision"):
        mean_variance(U, EST, late, DECISION, CASH)
    future_est = EST.model_copy(update={"rebalance_session": date(2026, 6, 2)})
    with pytest.raises(InputChronologyError):
        mean_variance(U, future_est, MU, DECISION, CASH)
    with pytest.raises(InputChronologyError):
        mean_variance(U, EST, MU, datetime(2026, 6, 1, 9, 30), CASH)


def test_exclusions_are_reported() -> None:
    u = TradableUniverse(
        date=SESSION, assets=("SPY", "TLT", "IEF"), excluded={"GLD": ExclusionReason.NO_METADATA}
    )
    mu = MU.model_copy(update={"values": {"SPY": 0.08, "GLD": 0.02}})
    tw, rep = mean_variance(u, EST, mu, DECISION, CASH)
    assert rep.assets == ("SPY",)
    assert rep.excluded == {
        "GLD": "not tradable (no_metadata)",
        "IEF": "no risk estimate",
        "TLT": "no expected return",
    }
    assert set(tw.weights) <= {"SPY"}


def test_infeasible_problem_falls_back_deterministically() -> None:
    # min_weight 0.4 on three assets with max_gross 1 is infeasible.
    s = MeanVarianceSettings(constraints=WeightConstraints(min_weight=0.4, max_weight=0.5))
    prev = {"SPY": 0.5, "TLT": 0.5}
    tw, rep = mean_variance(U, EST, MU, DECISION, CASH, s, previous=prev)
    assert rep.fallback == "previous_weights" and not rep.converged
    assert tw.weights == prev and tw.notes == ("fallback: previous_weights",)
    tw, rep = mean_variance(U, EST, MU, DECISION, CASH, s)
    assert rep.fallback == "cash" and tw.cash_weight == 1.0 and tw.weights == {}
