"""Execution-price and return-contract validation for a backtest.

:func:`validate_execution_inputs` checks, before a simulation starts, that the
data a run will use match its :class:`ReturnExecutionContract`:

* every asset declares the contract's research return convention and its
  research return series were computed with the contract's research spec;
* every execution price has the contract's execution field and adjustment
  policy (no silent mixing of adjusted / unadjusted values, also not across
  the observations of one asset), comes from the asset's provider and
  currency, and sits exactly at the session open (``open`` fills) or close
  (``close`` fills, 13:00 on early closes) of a trading session;
* the provider's declared price adjustment is compatible with the research
  convention (dividend-inclusive research returns need a dividend-adjusted or
  total-return provider series).

All problems are collected into one :class:`ContractValidationError`.
:func:`contract_record` returns the JSON record (with hash) stored in the
backtest manifest (Task 6.12).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from macrosignal.backtest.sessions import SessionResolver
from macrosignal.domain import AssetMetadata, MarketObservation, ReturnExecutionContract
from macrosignal.domain.manifest import stable_hash
from macrosignal.domain.market import AdjustmentPolicy, PriceField
from macrosignal.portfolio.returns import AssetReturnSeries

_DIVIDEND_POLICIES = frozenset(
    {AdjustmentPolicy.SPLIT_AND_DIVIDEND_ADJUSTED, AdjustmentPolicy.TOTAL_RETURN}
)


def _v(x: Any) -> str:
    return str(getattr(x, "value", x))


class ContractValidationError(ValueError):
    """Run inputs are inconsistent with the declared return / execution contract."""

    def __init__(self, problems: list[str]) -> None:
        self.problems = problems
        super().__init__("execution contract violated: " + "; ".join(problems))


def validate_execution_inputs(
    contract: ReturnExecutionContract,
    metadata: Mapping[str, AssetMetadata],
    execution_prices: Mapping[str, Sequence[MarketObservation]],
    research_returns: Mapping[str, AssetReturnSeries],
    resolver: SessionResolver,
) -> None:
    problems: list[str] = []
    rr = contract.research_return
    ep = contract.execution_price
    for asset_id in sorted(set(metadata) | set(execution_prices) | set(research_returns)):
        meta = metadata.get(asset_id)
        if meta is None:
            problems.append(f"{asset_id}: no asset metadata")
            continue
        if _v(meta.return_convention) != _v(rr.convention):
            problems.append(
                f"{asset_id}: declares {_v(meta.return_convention)}, contract uses "
                f"{_v(rr.convention)}"
            )
        if rr.includes_dividends and _v(meta.price_adjustment_policy) not in {
            _v(x) for x in _DIVIDEND_POLICIES
        }:
            problems.append(
                f"{asset_id}: provider adjustment {_v(meta.price_adjustment_policy)} cannot "
                f"supply dividend-inclusive {_v(rr.convention)} returns"
            )
        series = research_returns.get(asset_id)
        if series is None:
            problems.append(f"{asset_id}: no research return series")
        elif series.spec != rr:
            problems.append(f"{asset_id}: research returns computed with a different spec")
        prices = execution_prices.get(asset_id, ())
        if not prices:
            problems.append(f"{asset_id}: no execution prices")
        kinds = {(_v(p.field), _v(p.adjustment_policy)) for p in prices}
        if len(kinds) > 1:
            listed = sorted(f"{f}/{a}" for f, a in kinds)
            problems.append(f"{asset_id}: execution prices mix {listed}")
        seen: set[Any] = set()
        for p in prices:
            where = f"{asset_id}@{p.timestamp.isoformat()}"
            if p.asset_id != asset_id:
                problems.append(f"{where}: observation belongs to {p.asset_id}")
            got = (_v(p.field), _v(p.adjustment_policy))
            want = (_v(ep.field), _v(ep.adjustment_policy))
            if got != want:
                problems.append(f"{where}: {'/'.join(got)} is not the contract's {'/'.join(want)}")
                continue
            if p.provider != meta.provider or p.currency != meta.currency:
                problems.append(f"{where}: provider/currency differ from asset metadata")
            day = meta.local_date(p.timestamp)
            if not resolver.is_session(day):
                problems.append(f"{where}: not a trading session")
                continue
            expected = (
                resolver.open_time(day)
                if _v(ep.field) == PriceField.OPEN.value
                else resolver.close_time(day)
            )
            if p.timestamp != expected:
                problems.append(f"{where}: {_v(ep.field)} price is not stamped at {expected}")
            if day in seen:
                problems.append(f"{where}: duplicate execution price")
            seen.add(day)
    if problems:
        raise ContractValidationError(problems)


def contract_record(contract: ReturnExecutionContract) -> dict[str, Any]:
    """Manifest record of the chosen return / execution contract."""
    payload = contract.model_dump(mode="json")
    return {"contract_hash": stable_hash(payload), **payload}
