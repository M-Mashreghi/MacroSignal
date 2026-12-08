"""Variant search audit trail (task 7.10).

Every configuration tried during research - regime model, horizon, signal weights, decay,
universe, portfolio and cost settings - is registered in a :class:`SearchRegistry` *before* its
results are recorded.  The registry enforces a simple protocol:

1. **open**: :meth:`~SearchRegistry.register` variants (idempotent by parameter hash) and
   :meth:`~SearchRegistry.record` their train / validation values of the declared
   ``selection_metric``.  Results for unregistered variants are refused.
2. **freeze**: :meth:`~SearchRegistry.freeze_selection` picks the selected variant.  It must have a
   validation result; the registry stores who/when/why and a hash of all validation results.
3. **test**: :meth:`~SearchRegistry.record_test` is allowed only after the freeze and only for
   registered variants.  Test values never change the selection.

Registering a new variant or changing the selection after a test value has been seen is ad-hoc
test-set tuning.  It is refused unless the caller explicitly calls
:meth:`~SearchRegistry.reopen` with a reason; the reopen event is kept forever and marks the
registry ``test_contaminated`` so reports (task 7.11) must disclose it.

The registry serializes to canonical JSON; :meth:`to_record` is the ``search_registry`` mapping
expected by :func:`macrosignal.backtest.manifest.write_backtest` (``registry_id`` must equal the
run's ``search_registry_id``).
"""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from macrosignal.domain.manifest import canonical_json, stable_hash

SEARCH_REGISTRY_VERSION = "1"

JsonScalar = str | int | float | bool | None
ParamValue = JsonScalar | list[JsonScalar] | dict[str, JsonScalar]


class SearchDimension(StrEnum):
    MODEL = "model"
    HORIZON = "horizon"
    SIGNAL_WEIGHT = "signal_weight"
    DECAY = "decay"
    UNIVERSE = "universe"
    PORTFOLIO = "portfolio"
    COST = "cost"
    FEATURE = "feature"
    OTHER = "other"


class SearchProtocolError(RuntimeError):
    """Raised when the register → record → freeze → test order is violated."""


class Variant(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    variant_id: str
    family: str = Field(min_length=1)
    params: dict[str, ParamValue]
    dimensions: dict[str, SearchDimension]
    registered_at: AwareDatetime
    note: str = ""


class VariantResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    variant_id: str
    segment: Literal["train", "validation", "test"]
    metric: str
    value: float | None
    recorded_at: AwareDatetime
    split_plan_hash: str | None = None
    run_id: str | None = None
    extra: dict[str, float | None] = Field(default_factory=dict)


class SelectionRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    variant_id: str
    frozen_at: AwareDatetime
    metric: str
    direction: Literal["max", "min"]
    rationale: str
    validation_hash: str
    n_candidates: int


class ReopenEvent(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    at: AwareDatetime
    reason: str = Field(min_length=1)
    n_test_results_seen: int


class SearchSummary(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    registry_id: str
    n_variants: int
    n_with_validation: int
    families: dict[str, int]
    dimensions: dict[str, list[Any]]
    selection_metric: str
    selected: str | None
    n_test_evaluations: int
    test_contaminated: bool
    n_reopen: int


class SearchRegistry:
    """Append-only, file-serializable registry of every variant tried."""

    def __init__(
        self,
        registry_id: str,
        *,
        selection_metric: str,
        direction: Literal["max", "min"] = "max",
        protocol_id: str | None = None,
        created_at: datetime,
    ) -> None:
        if not registry_id:
            raise ValueError("registry_id is required")
        if created_at.tzinfo is None:
            raise ValueError("created_at must be timezone-aware")
        self.registry_id = registry_id
        self.selection_metric = selection_metric
        self.direction = direction
        self.protocol_id = protocol_id
        self.created_at = created_at
        self.variants: dict[str, Variant] = {}
        self.results: list[VariantResult] = []
        self.selection: SelectionRecord | None = None
        self.reopens: list[ReopenEvent] = []
        self._open_after_test = False

    # -- registration -----------------------------------------------------------------
    @staticmethod
    def variant_id_for(family: str, params: dict[str, ParamValue]) -> str:
        return "v-" + stable_hash({"family": family, "params": params}).split(":")[1][:16]

    @property
    def n_test_results(self) -> int:
        return sum(r.segment == "test" for r in self.results)

    def _guard_post_test(self, action: str) -> None:
        if self.n_test_results and not self._open_after_test:
            raise SearchProtocolError(
                f"cannot {action} after test results were seen; call reopen(reason) to record "
                "an explicit (disclosed) test-contaminated search"
            )

    def register(
        self,
        family: str,
        params: dict[str, ParamValue],
        dimensions: dict[str, SearchDimension | str],
        *,
        registered_at: datetime,
        note: str = "",
    ) -> str:
        missing = set(params) - set(dimensions)
        if missing:
            raise ValueError(f"every parameter needs a search dimension; missing {sorted(missing)}")
        vid = self.variant_id_for(family, params)
        if vid in self.variants:
            return vid
        self._guard_post_test("register a new variant")
        if self.selection is not None and not self._open_after_test:
            raise SearchProtocolError("selection is frozen; reopen(reason) to add variants")
        self.variants[vid] = Variant(
            variant_id=vid,
            family=family,
            params=params,
            dimensions={k: SearchDimension(v) for k, v in dimensions.items()},
            registered_at=registered_at,
            note=note,
        )
        return vid

    def record(
        self,
        variant_id: str,
        segment: Literal["train", "validation"],
        value: float | None,
        *,
        recorded_at: datetime,
        metric: str | None = None,
        split_plan_hash: str | None = None,
        run_id: str | None = None,
        extra: dict[str, float | None] | None = None,
    ) -> None:
        if variant_id not in self.variants:
            raise SearchProtocolError(f"variant {variant_id} is not registered")
        if segment not in ("train", "validation"):
            raise SearchProtocolError("use record_test for test results")
        if self.selection is not None and not self._open_after_test:
            raise SearchProtocolError("selection is frozen; no more train/validation results")
        self.results.append(
            VariantResult(
                variant_id=variant_id,
                segment=segment,
                metric=metric or self.selection_metric,
                value=value,
                recorded_at=recorded_at,
                split_plan_hash=split_plan_hash,
                run_id=run_id,
                extra=extra or {},
            )
        )

    # -- selection --------------------------------------------------------------------
    def validation_values(self) -> dict[str, float]:
        out: dict[str, float] = {}
        for r in self.results:
            if (
                r.segment == "validation"
                and r.metric == self.selection_metric
                and r.value is not None
            ):
                out[r.variant_id] = r.value
        return out

    def best_on_validation(self) -> str | None:
        vals = self.validation_values()
        if not vals:
            return None
        sign = 1.0 if self.direction == "max" else -1.0
        return sorted(vals, key=lambda v: (-sign * vals[v], v))[0]

    def freeze_selection(
        self, variant_id: str | None = None, *, frozen_at: datetime, rationale: str = ""
    ) -> SelectionRecord:
        if self.selection is not None and not self._open_after_test:
            raise SearchProtocolError("selection is already frozen")
        vals = self.validation_values()
        chosen = variant_id or self.best_on_validation()
        if chosen is None or chosen not in vals:
            raise SearchProtocolError("the selected variant needs a validation result")
        self.selection = SelectionRecord(
            variant_id=chosen,
            frozen_at=frozen_at,
            metric=self.selection_metric,
            direction=self.direction,
            rationale=rationale or f"best validation {self.selection_metric}",
            validation_hash=stable_hash(sorted(vals.items())),
            n_candidates=len(vals),
        )
        self._open_after_test = False
        return self.selection

    def record_test(
        self,
        variant_id: str,
        value: float | None,
        *,
        recorded_at: datetime,
        metric: str | None = None,
        run_id: str | None = None,
        split_plan_hash: str | None = None,
        extra: dict[str, float | None] | None = None,
    ) -> None:
        if self.selection is None:
            raise SearchProtocolError("freeze the selection before looking at test results")
        if variant_id not in self.variants:
            raise SearchProtocolError(f"variant {variant_id} is not registered")
        if recorded_at < self.selection.frozen_at:
            raise SearchProtocolError("test result predates the selection freeze")
        self.results.append(
            VariantResult(
                variant_id=variant_id,
                segment="test",
                metric=metric or self.selection_metric,
                value=value,
                recorded_at=recorded_at,
                split_plan_hash=split_plan_hash,
                run_id=run_id,
                extra=extra or {},
            )
        )

    def reopen(self, reason: str, *, at: datetime) -> None:
        """Explicitly allow further search after test results; permanently disclosed."""
        self.reopens.append(
            ReopenEvent(at=at, reason=reason, n_test_results_seen=self.n_test_results)
        )
        self._open_after_test = True

    @property
    def test_contaminated(self) -> bool:
        return any(e.n_test_results_seen > 0 for e in self.reopens)

    # -- reporting --------------------------------------------------------------------
    def summary(self) -> SearchSummary:
        families: dict[str, int] = defaultdict(int)
        dims: dict[str, set[str]] = defaultdict(set)
        for v in self.variants.values():
            families[v.family] += 1
            for k, d in v.dimensions.items():
                dims[f"{d.value}:{k}"].add(canonical_json(v.params[k]))
        return SearchSummary(
            registry_id=self.registry_id,
            n_variants=len(self.variants),
            n_with_validation=len(self.validation_values()),
            families=dict(sorted(families.items())),
            dimensions={k: _distinct_values(v) for k, v in sorted(dims.items())},
            selection_metric=self.selection_metric,
            selected=self.selection.variant_id if self.selection else None,
            n_test_evaluations=self.n_test_results,
            test_contaminated=self.test_contaminated,
            n_reopen=len(self.reopens),
        )

    def to_record(self) -> dict[str, Any]:
        return {
            "registry_id": self.registry_id,
            "version": SEARCH_REGISTRY_VERSION,
            "protocol_id": self.protocol_id,
            "selection_metric": self.selection_metric,
            "direction": self.direction,
            "created_at": self.created_at.isoformat(),
            "variants": [v.model_dump(mode="json") for v in self.variants.values()],
            "results": [r.model_dump(mode="json") for r in self.results],
            "selection": self.selection.model_dump(mode="json") if self.selection else None,
            "reopens": [e.model_dump(mode="json") for e in self.reopens],
            "open_after_test": self._open_after_test,
            "summary": self.summary().model_dump(mode="json"),
        }

    @property
    def registry_hash(self) -> str:
        return stable_hash(self.to_record())

    def save(self, path: Path | str) -> Path:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(canonical_json(self.to_record()) + "\n", encoding="utf-8")
        return p

    @classmethod
    def load(cls, path: Path | str) -> SearchRegistry:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        reg = cls(
            data["registry_id"],
            selection_metric=data["selection_metric"],
            direction=data["direction"],
            protocol_id=data["protocol_id"],
            created_at=datetime.fromisoformat(data["created_at"]),
        )
        for v in data["variants"]:
            var = Variant.model_validate(v)
            reg.variants[var.variant_id] = var
        reg.results = [VariantResult.model_validate(r) for r in data["results"]]
        reg.selection = (
            SelectionRecord.model_validate(data["selection"]) if data["selection"] else None
        )
        reg.reopens = [ReopenEvent.model_validate(e) for e in data["reopens"]]
        reg._open_after_test = bool(data["open_after_test"])
        return reg


def _distinct_values(encoded: set[str]) -> list[Any]:
    """Distinct parameter values: numeric/str values sorted naturally, others by JSON text."""
    parsed = [json.loads(x) for x in sorted(encoded)]
    numeric = all(isinstance(p, int | float) and not isinstance(p, bool) for p in parsed)
    if numeric or all(isinstance(p, str) for p in parsed):
        return sorted(parsed)
    return parsed
