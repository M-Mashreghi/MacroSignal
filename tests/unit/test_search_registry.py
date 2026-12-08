"""Task 7.10: variant search audit trail."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from macrosignal.evaluation.search_registry import (
    SearchDimension,
    SearchProtocolError,
    SearchRegistry,
)

T0 = datetime(2026, 1, 1, tzinfo=UTC)
DIMS = {
    "model": SearchDimension.MODEL,
    "horizon": "horizon",
    "decay": "decay",
    "universe": "universe",
    "max_weight": "portfolio",
}


def _params(h: int, decay: float) -> dict:
    return {
        "model": "hmm",
        "horizon": h,
        "decay": decay,
        "universe": ["SPY", "TLT", "GLD"],
        "max_weight": 0.6,
    }


def _registry() -> tuple[SearchRegistry, list[str]]:
    reg = SearchRegistry("search-1", selection_metric="sharpe", created_at=T0)
    ids = []
    for i, (h, d) in enumerate([(5, 0.9), (21, 0.9), (63, 0.95)]):
        vid = reg.register("signal", _params(h, d), DIMS, registered_at=T0)
        reg.record(vid, "train", 0.5 + i / 10, recorded_at=T0 + timedelta(hours=1))
        reg.record(vid, "validation", [0.2, 0.6, 0.4][i], recorded_at=T0 + timedelta(hours=1))
        ids.append(vid)
    return reg, ids


def test_registration_is_idempotent_and_requires_dimensions() -> None:
    reg, ids = _registry()
    assert reg.register("signal", _params(5, 0.9), DIMS, registered_at=T0) == ids[0]
    assert len(reg.variants) == 3
    with pytest.raises(ValueError):
        reg.register("signal", {"lookback": 3}, {}, registered_at=T0)


def test_unregistered_results_are_refused() -> None:
    reg, _ = _registry()
    with pytest.raises(SearchProtocolError):
        reg.record("v-unknown", "validation", 1.0, recorded_at=T0)


def test_selection_uses_validation_and_freezes() -> None:
    reg, ids = _registry()
    sel = reg.freeze_selection(frozen_at=T0 + timedelta(hours=2))
    assert sel.variant_id == ids[1] and sel.n_candidates == 3
    with pytest.raises(SearchProtocolError):
        reg.record(ids[0], "validation", 9.9, recorded_at=T0 + timedelta(hours=3))
    with pytest.raises(SearchProtocolError):
        reg.register("signal", _params(126, 0.9), DIMS, registered_at=T0 + timedelta(hours=3))


def test_test_results_need_freeze_and_block_new_tuning() -> None:
    reg, ids = _registry()
    with pytest.raises(SearchProtocolError):
        reg.record_test(ids[1], 0.3, recorded_at=T0)
    reg.freeze_selection(frozen_at=T0 + timedelta(hours=2))
    with pytest.raises(SearchProtocolError):
        reg.record_test(ids[1], 0.3, recorded_at=T0 + timedelta(hours=1))
    reg.record_test(ids[1], 0.3, recorded_at=T0 + timedelta(hours=3))
    with pytest.raises(SearchProtocolError):
        reg.register("signal", _params(126, 0.9), DIMS, registered_at=T0 + timedelta(hours=4))
    assert not reg.test_contaminated
    reg.reopen("try longer horizon after seeing test", at=T0 + timedelta(hours=5))
    vid = reg.register("signal", _params(126, 0.9), DIMS, registered_at=T0 + timedelta(hours=5))
    reg.record(vid, "validation", 0.9, recorded_at=T0 + timedelta(hours=5))
    reg.freeze_selection(frozen_at=T0 + timedelta(hours=6))
    s = reg.summary()
    assert s.test_contaminated and s.n_reopen == 1 and s.n_variants == 4 and s.selected == vid


def test_summary_lists_search_breadth() -> None:
    reg, _ = _registry()
    s = reg.summary()
    assert s.n_variants == 3 and s.n_with_validation == 3
    assert s.dimensions["horizon:horizon"] == [5, 21, 63]
    assert s.dimensions["decay:decay"] == [0.9, 0.95]
    assert s.families == {"signal": 3}


def test_roundtrip_and_manifest_record(tmp_path) -> None:
    reg, ids = _registry()
    reg.freeze_selection(frozen_at=T0 + timedelta(hours=2))
    reg.record_test(ids[1], 0.3, recorded_at=T0 + timedelta(hours=3))
    path = reg.save(tmp_path / "search.json")
    again = SearchRegistry.load(path)
    assert again.registry_hash == reg.registry_hash
    rec = again.to_record()
    assert rec["registry_id"] == "search-1"
    assert rec["selection"]["variant_id"] == ids[1]
    with pytest.raises(SearchProtocolError):
        again.register("signal", _params(2, 0.5), DIMS, registered_at=T0 + timedelta(days=1))
