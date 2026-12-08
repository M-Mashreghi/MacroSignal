"""Shared fixtures for dashboard tests: a registry with one completed synthetic run."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fakes_eval import suite
from macrosignal.artifacts import ArtifactRegistry
from macrosignal.backtest.ablation import SuiteResult
from macrosignal.backtest.costs import CostModel
from macrosignal.backtest.manifest import write_backtest
from macrosignal.backtest.synthetic import synthetic_contract
from macrosignal.config.models import CostSpec
from macrosignal.dashboard.bundle import write_dashboard_bundle
from macrosignal.domain.manifest import ConfigRecord, ResearchRun, ResearchSnapshot, stable_hash

COMMIT = "0123456789abcdef0123456789abcdef01234567"
CREATED = datetime(2026, 12, 8, 3, tzinfo=UTC)


def make_run(seed: int = 5) -> ResearchRun:
    snap = ResearchSnapshot.create(
        as_of=datetime(2023, 12, 29, 21, tzinfo=UTC),
        input_snapshot_ids=["syn_SPY", "syn_TLT", "syn_GLD"],
        config_hash=stable_hash({"syn": 1}),
        code_commit=COMMIT,
        created_at=CREATED,
    )
    configs = {
        s: ConfigRecord.from_content(s, "inline", {"slot": s})
        for s in ("feature", "regime", "signal", "portfolio", "execution")
    }
    return ResearchRun.create(
        snapshot=snap,
        protocol_id="H0_synthetic",
        protocol_version="1",
        configs=configs,
        search_registry_id="search_dash",
        seed=seed,
        code_commit=COMMIT,
        created_at=CREATED,
    )


def small_suite() -> SuiteResult:
    return suite()


def write_run(
    root: Path,
    panels: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
    *,
    with_backtest: bool = True,
    run: ResearchRun | None = None,
) -> tuple[ArtifactRegistry, ResearchRun]:
    reg = ArtifactRegistry(root / "data", root / "reports")
    run = run or make_run()
    if with_backtest:
        write_backtest(
            reg,
            run,
            small_suite(),
            contract=synthetic_contract("next_session_close"),
            costs=CostModel.from_config(CostSpec(base_bps=5, stressed_bps=15)),
            search_registry={"registry_id": run.search_registry_id},
            created_at=CREATED,
        )
    write_dashboard_bundle(reg, run, panels or {}, created_at=CREATED)
    return reg, run


def app_test(root: Path, page: str | None = None):  # type: ignore[no-untyped-def]
    """Headless Streamlit AppTest of the dashboard over the registry under ``root``."""
    from streamlit.testing.v1 import AppTest

    code = (
        "from macrosignal.artifacts import ArtifactRegistry\n"
        "from macrosignal.dashboard.app import main\n"
        "from macrosignal.dashboard.store import RunStore\n"
        f"main(RunStore(ArtifactRegistry({str(root / 'data')!r}, {str(root / 'reports')!r})))\n"
    )
    at = AppTest.from_string(code, default_timeout=60).run()
    if page is not None:
        at.sidebar.radio[0].set_value(page).run()
    return at
