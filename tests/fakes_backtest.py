"""Synthetic market data and contracts shared by the Phase 6 backtest tests."""

from __future__ import annotations

from datetime import UTC, date, datetime

import numpy as np

from macrosignal.backtest.sessions import SessionResolver
from macrosignal.calendar.trading import UsTradingCalendar
from macrosignal.domain import (
    AssetMetadata,
    CashReturnSpec,
    ExecutionPriceSpec,
    MarketObservation,
    ResearchReturnSpec,
    ReturnExecutionContract,
    RiskFreeSpec,
    get_execution_preset,
)
from macrosignal.portfolio.returns import AssetReturnSeries, compute_returns

CAL = UsTradingCalendar()
RESOLVER = SessionResolver(CAL)
START = date(2024, 1, 2)
END = date(2025, 12, 31)
SESSIONS = CAL.sessions(START, END)
RETRIEVED = datetime(2026, 1, 31, tzinfo=UTC)
RESEARCH = ResearchReturnSpec(
    convention="adjusted_close_to_adjusted_close",
    price_field="adjusted_close",
    adjustment_policy="split_and_dividend_adjusted",
)
#: First tradable dates: GLD "lists" mid-sample to exercise the lifecycle gate.
INCEPTION = {"SPY": START, "TLT": START, "GLD": date(2024, 7, 1)}
DRIFT = {"SPY": 0.0004, "TLT": 0.0001, "GLD": 0.0002}
VOL = {"SPY": 0.011, "TLT": 0.008, "GLD": 0.009}


def contract(preset: str = "next_session_close") -> ReturnExecutionContract:
    p = get_execution_preset(preset)
    return ReturnExecutionContract(
        research_return=RESEARCH,
        execution_price=ExecutionPriceSpec(
            field=p.execution_field, adjustment_policy="split_adjusted"
        ),
        preset=p,
        cash=CashReturnSpec(mode="zero"),
        risk_free=RiskFreeSpec(mode="zero"),
        reconciliation="research_returns_raw_fills_for_timing_and_costs",
    )


def metadata(asset: str) -> AssetMetadata:
    return AssetMetadata(
        asset_id=asset,
        role={"SPY": "broad_us_equity", "TLT": "long_duration_treasury", "GLD": "gold"}[asset],
        provider="SYN",
        currency="USD",
        timezone="America/New_York",
        first_tradable_date=INCEPTION[asset],
        coverage_start=INCEPTION[asset],
        price_adjustment_policy="split_and_dividend_adjusted",
        return_convention="adjusted_close_to_adjusted_close",
    )


METADATA = {a: metadata(a) for a in ("SPY", "TLT", "GLD")}


def _path(asset: str) -> dict[date, float]:
    rng = np.random.default_rng(sum(map(ord, asset)))
    days = [d for d in SESSIONS if d >= INCEPTION[asset]]
    r = DRIFT[asset] + VOL[asset] * rng.standard_normal(len(days))
    return {d: float(100 * np.prod(1 + r[: i + 1])) for i, d in enumerate(days)}


PATHS = {a: _path(a) for a in METADATA}


def _obs(asset: str, ts: datetime, field: str, adj: str, value: float) -> MarketObservation:
    return MarketObservation(
        asset_id=asset,
        timestamp=ts,
        field=field,
        value=value,
        currency="USD",
        provider="SYN",
        adjustment_policy=adj,
        retrieved_at=RETRIEVED,
        snapshot_id=f"syn_{asset}",
    )


def research_prices(asset: str) -> list[MarketObservation]:
    return [
        _obs(asset, CAL.session_close(d), "adjusted_close", "split_and_dividend_adjusted", v)
        for d, v in PATHS[asset].items()
    ]


def execution_prices(asset: str, field: str = "close") -> list[MarketObservation]:
    # Raw closes sit 2% above the dividend-adjusted series (a stylized dividend gap).
    stamp = CAL.session_close if field == "close" else CAL.session_open
    return [
        _obs(asset, stamp(d), field, "split_adjusted", v * 1.02) for d, v in PATHS[asset].items()
    ]


def returns() -> dict[str, AssetReturnSeries]:
    return {
        a: compute_returns(METADATA[a], research_prices(a), RESEARCH, CAL, START, END)
        for a in METADATA
    }


def universe_fn(metadata: dict[str, AssetMetadata] | None = None):  # type: ignore[no-untyped-def]
    """Tradable universe per session from asset metadata (lifecycle + coverage)."""
    from macrosignal.portfolio.universe import ExclusionReason, TradableUniverse

    meta = metadata or METADATA

    def resolve(d: date) -> TradableUniverse:
        assets, excluded = [], {}
        for a, m in meta.items():
            if d < m.first_tradable_date:
                excluded[a] = ExclusionReason.BEFORE_INCEPTION
            elif m.last_tradable_date is not None and d > m.last_tradable_date:
                excluded[a] = ExclusionReason.AFTER_LAST_TRADABLE
            else:
                assets.append(a)
        return TradableUniverse(date=d, assets=tuple(assets), excluded=excluded)

    return resolve


def synthetic_components(ctx):  # type: ignore[no-untyped-def]
    """Deterministic component scores from returns visible at the decision.

    Regime: risk-on (+1 SPY / -1 TLT) when SPY's trailing 20-session return is
    positive, else the reverse.  Surprise: a constant +0.5 tilt to GLD.  Trend:
    sign of each asset's trailing 60-session return.  Inputs are stamped at the
    close of the latest visible session.
    """
    from macrosignal.backtest.ablation import ComponentInputs
    from macrosignal.backtest.gate import GateInput
    from macrosignal.signals.regime_score import RegimeAssetScore
    from macrosignal.signals.surprise_score import SurpriseAssetScore
    from macrosignal.signals.trend import TrendSignal, TrendStatus

    t = ctx.decision_time
    spy = sorted(ctx.visible_returns("SPY").items())
    momentum = float(np.prod([1 + r for _, r in spy[-20:]]) - 1) if spy else 0.0
    on = 1.0 if momentum > 0 else -1.0
    regime = {
        a: RegimeAssetScore(
            as_of=t,
            asset_id=a,
            score=s,
            raw_score=s,
            confidence_weight=1.0,
            decomposition={"risk_on": s},
            map_id="syn",
            regime_fit_id="syn_fit",
        )
        for a, s in {"SPY": on, "TLT": -on, "GLD": 0.0}.items()
    }
    surprise = {
        "GLD": SurpriseAssetScore(
            as_of=t,
            asset_id="GLD",
            mode="forecast_error",
            label="forecast_error",
            score=0.5,
            contributions=(),
            missing_factors=(),
            map_id="syn",
        )
    }
    trend = {}
    for a in ("SPY", "TLT", "GLD"):
        hist = sorted(ctx.visible_returns(a).items())[-60:]
        if len(hist) < 60:
            trend[a] = TrendSignal(
                asset_id=a,
                decision_session=ctx.timeline.signal_session,
                status=TrendStatus.MISSING,
                lookback_days=60,
            )
            continue
        tr = float(np.prod([1 + r for _, r in hist]) - 1)
        trend[a] = TrendSignal(
            asset_id=a,
            decision_session=ctx.timeline.signal_session,
            status=TrendStatus.OK,
            direction=1 if tr > 0 else -1,
            trailing_return=tr,
            n_returns=60,
            lookback_days=60,
        )
    last = spy[-1][0] if spy else None
    inputs = (
        (GateInput(source="market", feature="SPY momentum", available_at=CAL.session_close(last)),)
        if last
        else ()
    )
    return ComponentInputs(regime=regime, surprise=surprise, trend=trend, inputs=inputs)
