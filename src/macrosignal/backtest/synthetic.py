"""Deterministic **synthetic** market scenario for regression tests and the demo.

Nothing here is real market data.  Prices are seeded geometric random walks
for three stylized assets (``SPY``-like equity, ``TLT``-like duration, ``GLD``
-like gold that "lists" mid-sample to exercise the lifecycle gate), stamped at
NYSE session closes, with research (dividend-adjusted) and execution (raw)
price fields.  Component scores are simple deterministic functions of returns
visible at each decision.  Everything is reproducible from the seed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime

import numpy as np

from macrosignal.backtest.ablation import ComponentInputs
from macrosignal.backtest.gate import GateInput
from macrosignal.backtest.sessions import SessionResolver
from macrosignal.backtest.simulator import DecisionContext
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
from macrosignal.domain.execution import CashReturnMode, ReconciliationPolicy, RiskFreeMode
from macrosignal.domain.expectation import SurpriseMode
from macrosignal.domain.market import AdjustmentPolicy, PriceField, ReturnConvention
from macrosignal.portfolio.returns import AssetReturnSeries, compute_returns
from macrosignal.portfolio.universe import ExclusionReason, TradableUniverse
from macrosignal.signals.regime_score import RegimeAssetScore
from macrosignal.signals.surprise_score import SurpriseAssetScore
from macrosignal.signals.trend import TrendSignal, TrendStatus

PROVIDER = "SYNTHETIC"
RESEARCH = ResearchReturnSpec(
    convention=ReturnConvention.ADJUSTED_CLOSE_TO_ADJUSTED_CLOSE,
    price_field=PriceField.ADJUSTED_CLOSE,
    adjustment_policy=AdjustmentPolicy.SPLIT_AND_DIVIDEND_ADJUSTED,
)
ROLES = {"SPY": "broad_us_equity", "TLT": "long_duration_treasury", "GLD": "gold"}
DRIFT = {"SPY": 0.0004, "TLT": 0.0001, "GLD": 0.0002}
VOL = {"SPY": 0.011, "TLT": 0.008, "GLD": 0.009}


def synthetic_contract(preset: str = "next_session_close") -> ReturnExecutionContract:
    p = get_execution_preset(preset)
    return ReturnExecutionContract(
        research_return=RESEARCH,
        execution_price=ExecutionPriceSpec(
            field=p.execution_field, adjustment_policy=AdjustmentPolicy.SPLIT_ADJUSTED
        ),
        preset=p,
        cash=CashReturnSpec(mode=CashReturnMode.ZERO),
        risk_free=RiskFreeSpec(mode=RiskFreeMode.ZERO),
        reconciliation=ReconciliationPolicy.RESEARCH_RETURNS_RAW_FILLS_FOR_TIMING_AND_COSTS,
    )


@dataclass
class SyntheticMarket:
    start: date
    end: date
    seed: int = 0
    gld_listing: date | None = None
    calendar: UsTradingCalendar = field(default_factory=UsTradingCalendar)

    def __post_init__(self) -> None:
        self.resolver = SessionResolver(self.calendar)
        self.sessions = self.calendar.sessions(self.start, self.end)
        listing = self.gld_listing or self.sessions[len(self.sessions) // 4]
        self.inception = {"SPY": self.sessions[0], "TLT": self.sessions[0], "GLD": listing}
        self.metadata = {a: self._meta(a) for a in ROLES}
        self.paths = {a: self._path(a) for a in ROLES}
        self.retrieved = datetime.combine(self.end, datetime.min.time(), tzinfo=UTC)

    def _meta(self, a: str) -> AssetMetadata:
        return AssetMetadata(
            asset_id=a,
            role=ROLES[a],
            provider=PROVIDER,
            currency="USD",
            timezone="America/New_York",
            first_tradable_date=self.inception[a],
            coverage_start=self.inception[a],
            price_adjustment_policy=AdjustmentPolicy.SPLIT_AND_DIVIDEND_ADJUSTED,
            return_convention=ReturnConvention.ADJUSTED_CLOSE_TO_ADJUSTED_CLOSE,
        )

    def _path(self, a: str) -> dict[date, float]:
        rng = np.random.default_rng(self.seed * 1000 + sum(map(ord, a)))
        days = [d for d in self.sessions if d >= self.inception[a]]
        r = DRIFT[a] + VOL[a] * rng.standard_normal(len(days))
        levels = 100.0 * np.cumprod(1.0 + r)
        return {d: float(v) for d, v in zip(days, levels, strict=True)}

    def _obs(
        self, a: str, ts: datetime, fld: PriceField, adj: AdjustmentPolicy, v: float
    ) -> MarketObservation:
        return MarketObservation(
            asset_id=a,
            timestamp=ts,
            field=fld,
            value=v,
            currency="USD",
            provider=PROVIDER,
            adjustment_policy=adj,
            retrieved_at=max(ts, self.retrieved),
            snapshot_id=f"synthetic_{a}_{self.seed}",
        )

    def research_prices(self, a: str) -> list[MarketObservation]:
        return [
            self._obs(
                a,
                self.calendar.session_close(d),
                PriceField.ADJUSTED_CLOSE,
                AdjustmentPolicy.SPLIT_AND_DIVIDEND_ADJUSTED,
                v,
            )
            for d, v in self.paths[a].items()
        ]

    def execution_prices(self, a: str) -> list[MarketObservation]:
        return [
            self._obs(
                a,
                self.calendar.session_close(d),
                PriceField.CLOSE,
                AdjustmentPolicy.SPLIT_ADJUSTED,
                v * 1.02,
            )
            for d, v in self.paths[a].items()
        ]

    def returns(self) -> dict[str, AssetReturnSeries]:
        return {
            a: compute_returns(
                self.metadata[a],
                self.research_prices(a),
                RESEARCH,
                self.calendar,
                self.start,
                self.end,
            )
            for a in ROLES
        }

    def universe(self, d: date) -> TradableUniverse:
        assets, excluded = [], {}
        for a, m in self.metadata.items():
            if d < m.first_tradable_date:
                excluded[a] = ExclusionReason.BEFORE_INCEPTION
            else:
                assets.append(a)
        return TradableUniverse(date=d, assets=tuple(assets), excluded=excluded)

    def components(self, ctx: DecisionContext) -> ComponentInputs:
        """Regime (SPY 20-session momentum), constant GLD surprise tilt, 60-session trend."""
        t = ctx.decision_time
        spy = sorted(ctx.visible_returns("SPY").items())
        mom = float(np.prod([1 + r for _, r in spy[-20:]]) - 1) if spy else 0.0
        on = 1.0 if mom > 0 else -1.0
        regime = {
            a: RegimeAssetScore(
                as_of=t,
                asset_id=a,
                score=s,
                raw_score=s,
                confidence_weight=1.0,
                decomposition={"risk_on": s},
                map_id="synthetic",
                regime_fit_id="synthetic_momentum",
            )
            for a, s in {"SPY": on, "TLT": -on, "GLD": 0.0}.items()
        }
        surprise = {
            "GLD": SurpriseAssetScore(
                as_of=t,
                asset_id="GLD",
                mode=SurpriseMode.FORECAST_ERROR,
                label="forecast_error",
                score=0.5,
                contributions=(),
                missing_factors=(),
                map_id="synthetic",
            )
        }
        trend: dict[str, TrendSignal] = {}
        for a in ROLES:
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
        inputs: tuple[GateInput, ...] = ()
        if spy:
            inputs = (
                GateInput(
                    source="market",
                    feature="SPY momentum",
                    available_at=self.calendar.session_close(spy[-1][0]),
                ),
            )
        return ComponentInputs(regime=regime, surprise=surprise, trend=trend, inputs=inputs)
