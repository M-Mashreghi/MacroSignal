"""Execution-price & return-contract validator (Task 6.7)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from fakes_backtest import (
    METADATA,
    RESEARCH,
    RESOLVER,
    contract,
    execution_prices,
    returns,
)
from macrosignal.backtest.contract import (
    ContractValidationError,
    contract_record,
    validate_execution_inputs,
)
from macrosignal.domain import ResearchReturnSpec

RET = returns()
PRICES = {a: execution_prices(a) for a in METADATA}


def _check(**kw):  # type: ignore[no-untyped-def]
    args = dict(
        contract=contract(),
        metadata=METADATA,
        execution_prices=PRICES,
        research_returns=RET,
        resolver=RESOLVER,
    )
    args.update(kw)
    validate_execution_inputs(**args)


def _problems(**kw) -> list[str]:  # type: ignore[no-untyped-def]
    with pytest.raises(ContractValidationError) as exc:
        _check(**kw)
    return exc.value.problems


def test_consistent_inputs_pass() -> None:
    _check()
    _check(
        contract=contract("next_session_open"),
        execution_prices={a: execution_prices(a, "open") for a in METADATA},
    )


def test_wrong_execution_field_or_adjustment() -> None:
    probs = _problems(contract=contract("next_session_open"))  # close prices, open preset
    assert any("is not the contract's open/split_adjusted" in p for p in probs)
    adj = [p.model_copy(update={"adjustment_policy": "unadjusted"}) for p in PRICES["SPY"][:3]]
    probs = _problems(execution_prices={**PRICES, "SPY": adj + PRICES["SPY"][3:]})
    assert any("SPY: execution prices mix" in p for p in probs)


def test_timestamps_provider_and_duplicates() -> None:
    p0 = PRICES["TLT"][0]
    shifted = p0.model_copy(update={"timestamp": p0.timestamp - timedelta(minutes=1)})
    probs = _problems(execution_prices={**PRICES, "TLT": [shifted, *PRICES["TLT"][1:]]})
    assert any("is not stamped at" in p for p in probs)
    other = p0.model_copy(update={"provider": "OTHER"})
    probs = _problems(execution_prices={**PRICES, "TLT": [other, *PRICES["TLT"]]})
    assert any("provider/currency" in p for p in probs) and any("duplicate" in p for p in probs)


def test_research_returns_and_metadata_must_match_contract() -> None:
    price_only = ResearchReturnSpec(
        convention="close_to_close_price_only",
        price_field="close",
        adjustment_policy="split_adjusted",
    )
    bad = {**RET, "GLD": RET["GLD"].model_copy(update={"spec": price_only})}
    assert any("GLD: research returns computed" in p for p in _problems(research_returns=bad))
    meta = {
        **METADATA,
        "SPY": METADATA["SPY"].model_copy(update={"price_adjustment_policy": "split_adjusted"}),
    }
    assert any("cannot supply dividend-inclusive" in p for p in _problems(metadata=meta))
    assert RESEARCH == RET["SPY"].spec
    missing = _problems(execution_prices={a: v for a, v in PRICES.items() if a != "GLD"})
    assert "GLD: no execution prices" in missing


def test_contract_record_for_manifest() -> None:
    rec = contract_record(contract())
    assert rec["preset"]["name"] == "next_session_close"
    assert rec["execution_price"] == {"field": "close", "adjustment_policy": "split_adjusted"}
    assert rec["contract_hash"] == contract_record(contract())["contract_hash"]
    assert rec["contract_hash"] != contract_record(contract("same_day_close"))["contract_hash"]
