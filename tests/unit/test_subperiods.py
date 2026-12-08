"""Subperiod / crisis robustness analysis (Task 7.7)."""

from __future__ import annotations

import math
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from fakes_eval import rf_zero, suite
from macrosignal.evaluation.metrics import MetricsError, holding_returns
from macrosignal.evaluation.subperiods import SubperiodSpec, subperiod_analysis

ROOT = Path(__file__).resolve().parents[2]
SPEC = SubperiodSpec.load(ROOT / "configs/evaluation/subperiods_v1.yaml")
RES = suite().results["static"]
RET = {d: RES.gross()[d] for d in holding_returns(RES)}
RF = {d: v for d, v in rf_zero().as_dict().items() if v is not None}
LATER = datetime(2027, 1, 1, tzinfo=UTC)


def test_spec_is_valid_and_hashed() -> None:
    assert SPEC.name == "subperiods_v1" and SPEC.spec_hash.startswith("sha256:")
    assert {w.name for w in SPEC.crises} >= {"gfc", "covid", "inflation_2022"}
    bad = SPEC.model_dump()
    bad["crises"] = [*bad["crises"], {"name": "x", "start": "2020-03-01", "end": "2020-04-01"}]
    with pytest.raises(ValidationError, match="overlap"):
        SubperiodSpec.model_validate(bad)


def test_partitions_cover_and_shares_add_up() -> None:
    rep = subperiod_analysis(RET, RF, SPEC, frozen_before=LATER)
    w = {x.name: x for x in rep.windows}
    assert w["crisis"].n_sessions + w["non_crisis"].n_sessions == len(RET)
    assert w["crisis"].log_return_share + w["non_crisis"].log_return_share == pytest.approx(1.0)  # type: ignore[operator]
    subs = [x for x in rep.windows if x.group == "subperiod"]
    assert sum(x.n_sessions for x in subs) == len(RET)
    assert w["2000s"].n_sessions == 0 and w["2000s"].ann_return is None
    assert w["inflation_2022"].n_sessions > 100 and w["gfc"].n_sessions == 0
    assert rep.spec_hash == SPEC.spec_hash


def test_concentration_flag() -> None:
    days = [date(2021, 1, 4) + timedelta(days=i) for i in range(800)]
    flat = {d: (0.05 if d == date(2022, 3, 1) else 0.0001) for d in days}
    rf = dict.fromkeys(days, 0.0)
    rep = subperiod_analysis(flat, rf, SPEC, frozen_before=LATER)
    assert rep.best_year == 2022 and rep.concentrated
    assert rep.best_episode == "inflation_2022"
    total = sum(math.log1p(v) for v in flat.values())
    assert rep.best_year_share == pytest.approx(
        sum(math.log1p(v) for d, v in flat.items() if d.year == 2022) / total
    )
    even = {d: 0.0003 for d in days}
    assert not subperiod_analysis(even, rf, SPEC, frozen_before=LATER).concentrated


def test_partitions_must_be_fixed_before_reading_results() -> None:
    with pytest.raises(MetricsError, match="fixed before"):
        subperiod_analysis(RET, RF, SPEC, frozen_before=datetime(2026, 1, 1, tzinfo=UTC))
