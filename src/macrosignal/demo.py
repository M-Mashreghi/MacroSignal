"""Offline free-research demo pipeline (task 8.9).

Every stage reads the previous stage's **registered artifact** and writes its own, so the CLI can
run them one by one (``macrosignal data build`` → ``features build`` → ``regimes fit`` →
``backtest run`` → ``report build``) or all at once (``macrosignal demo``).

Nothing here is real data.  The dataset is synthetic and fully determined by :class:`DemoConfig`:

* macro: monthly ``growth`` / ``inflation`` releases (08:30 New York, mid-month after the reference
  month) drawn around two persistent regimes;
* market: the seeded :class:`~macrosignal.backtest.synthetic.SyntheticMarket` (SPY-, TLT- and
  GLD-like assets; GLD lists mid-sample).

Free-research mode means no consensus data: surprises are **forecast errors** against a naive
model forecast (the previous release, created before the new one) and are labelled as such.

Stages:

``data``      raw snapshot: macro releases + market research prices;
``features``  weekly point-in-time ragged-edge feature frame (value, availability, ages, stale);
``regimes``   yearly walk-forward HMM refits on history only, aligned to canonical quadrant
              identities, filtered probabilities for the following year (+ diagnostics);
``backtest``  standard ablation suite (benchmarks, signal, ablations) with recorded gate inputs,
              written with :func:`~macrosignal.backtest.manifest.write_backtest`;
``report``    forecast-error records, event study, search registry and selection disclosure,
              the research report and the dashboard bundle.
"""

from __future__ import annotations

import json
import math
import subprocess
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np

from macrosignal.artifacts import ArtifactKind, ArtifactRecord, ArtifactRegistry, dump_json_bytes
from macrosignal.backtest.ablation import SuiteResult, run_suite, standard_suite
from macrosignal.backtest.costs import CostModel
from macrosignal.backtest.manifest import write_backtest
from macrosignal.backtest.simulator import Simulator
from macrosignal.backtest.synthetic import SyntheticMarket, synthetic_contract
from macrosignal.config.models import CostSpec
from macrosignal.dashboard import (
    audit_view,
    event_view,
    macro_view,
    portfolio_view,
    regime_view,
    release_view,
)
from macrosignal.dashboard.bundle import write_dashboard_bundle
from macrosignal.domain import CashReturnSpec, ExpectationType, RiskFreeSpec, SurpriseMode
from macrosignal.domain.execution import CashReturnMode, RiskFreeMode
from macrosignal.domain.manifest import ConfigRecord, ResearchRun, ResearchSnapshot, stable_hash
from macrosignal.domain.market import AdjustmentPolicy, PriceField
from macrosignal.domain.regime import RegimeObservation
from macrosignal.evaluation.metrics import strategy_metrics
from macrosignal.evaluation.search_registry import SearchRegistry
from macrosignal.evaluation.selection_bias import selection_disclosure
from macrosignal.event_study.daily_windows import DailyWindow, EventWindowReturn, WindowStatus
from macrosignal.event_study.statistics import EventStudySettings
from macrosignal.features.frame import AsOfFeatureFrame, PanelCell, SourceKind
from macrosignal.portfolio.allocation import RebalanceSchedule, StaticAllocationSpec
from macrosignal.portfolio.cash import cash_returns, risk_free_returns
from macrosignal.portfolio.validator import WeightConstraints
from macrosignal.regimes.alignment import (
    AlignmentResult,
    AlignmentStatus,
    CanonicalStateSet,
    align_states,
    apply_alignment,
    bootstrap_canonical,
    roll_forward,
)
from macrosignal.regimes.diagnostics import regime_diagnostics
from macrosignal.regimes.hmm import HmmConfig, fit_hmm
from macrosignal.reporting.report import (
    Finding,
    PitCheck,
    ReportInputs,
    ReportSection,
    ReportTable,
    SourceProvenance,
    build_report,
    metrics_table,
)
from macrosignal.signals.combined import ComponentWeights
from macrosignal.surprises.engine import SurpriseRecord, SurpriseStatus

NY = ZoneInfo("America/New_York")
DEMO_VERSION = "1"
DEMO_CREATED = datetime(2026, 1, 1, tzinfo=UTC)
FEATURES = ("growth", "inflation")
CENTROIDS = {0: (1.5, -1.0), 1: (-1.5, 1.0)}
STALE_AFTER_DAYS = 45.0
ZERO_COMMIT = "0" * 40
RISK_FREE = RiskFreeSpec(mode=RiskFreeMode.ZERO)


class DemoError(RuntimeError):
    pass


@dataclass(frozen=True)
class DemoConfig:
    seed: int = 11
    start: date = date(2019, 1, 2)
    end: date = date(2023, 12, 29)
    gld_listing: date = date(2020, 7, 1)
    regime_block_months: int = 9
    noise: float = 0.6
    base_cost_bps: float = 5.0
    stressed_cost_bps: float = 15.0
    validation_end: date = date(2021, 12, 31)
    code_commit: str = field(default=ZERO_COMMIT, compare=False)

    def identity(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("code_commit")
        return {k: (v.isoformat() if isinstance(v, date) else v) for k, v in data.items()}

    @property
    def tag(self) -> str:
        return "demo_" + stable_hash({"v": DEMO_VERSION, **self.identity()}).split(":")[1][:12]

    def artifact_id(self, stage: str) -> str:
        return f"{self.tag}_{stage}"

    def market(self) -> SyntheticMarket:
        return SyntheticMarket(self.start, self.end, seed=self.seed, gld_listing=self.gld_listing)


def git_commit(root: Path | None = None) -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=root,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return ZERO_COMMIT
    return out if len(out) == 40 else ZERO_COMMIT


def _read_json(registry: ArtifactRegistry, artifact_id: str, name: str) -> Any:
    try:
        if not registry.verify(artifact_id):
            raise DemoError(f"artifact {artifact_id} failed hash verification")
        return json.loads(registry.read_files(artifact_id)[name])
    except KeyError as exc:
        raise DemoError(
            f"artifact {artifact_id} not found; run the previous pipeline stage first"
        ) from exc


# --------------------------------------------------------------------------- data
def _month_end(y: int, m: int) -> date:
    nxt = date(y + (m == 12), 1 if m == 12 else m + 1, 1)
    return nxt - timedelta(days=1)


def synthetic_releases(cfg: DemoConfig) -> list[dict[str, Any]]:
    rng = np.random.default_rng(cfg.seed)
    out: list[dict[str, Any]] = []
    y, m, k = cfg.start.year - 1, 1, 0
    while date(y, m, 1) <= cfg.end:
        regime = (k // cfg.regime_block_months) % 2
        rel_y, rel_m = (y + (m == 12), 1 if m == 12 else m + 1)
        release_at = datetime.combine(date(rel_y, rel_m, 15), time(8, 30), NY)
        vals = np.array(CENTROIDS[regime]) + rng.normal(0, cfg.noise, size=2)
        for name, v in zip(FEATURES, vals, strict=True):
            out.append(
                {
                    "series": name,
                    "reference_start": date(y, m, 1).isoformat(),
                    "reference_end": _month_end(y, m).isoformat(),
                    "value": float(v),
                    "release_at": release_at.isoformat(),
                    "availability_precision": "exact_timestamp",
                    "release_stage": "initial",
                    "true_regime": regime,
                }
            )
        y, m, k = (y + (m == 12), 1 if m == 12 else m + 1, k + 1)
    return out


def stage_data(cfg: DemoConfig, registry: ArtifactRegistry) -> ArtifactRecord:
    m = cfg.market()
    prices = {
        a: [{"session": o.timestamp.isoformat(), "value": o.value} for o in m.research_prices(a)]
        for a in sorted(m.metadata)
    }
    files = {
        "config.json": dump_json_bytes(cfg.identity()),
        "macro_releases.json": dump_json_bytes(synthetic_releases(cfg)),
        "market_research_prices.json": dump_json_bytes(prices),
        "README.txt": b"Synthetic demo data generated from the seed in config.json; not real.\n",
    }
    return registry.register(
        ArtifactKind.RAW_SNAPSHOT,
        cfg.artifact_id("data"),
        files,
        created_at=DEMO_CREATED,
        source="synthetic",
        snapshot_id=cfg.artifact_id("data"),
        metadata={"synthetic": True},
    )


# --------------------------------------------------------------------------- features
def decision_times(cfg: DemoConfig) -> list[datetime]:
    m = cfg.market()
    weekly = [d for i, d in enumerate(m.sessions) if i % 5 == 0]
    return [datetime.combine(d, time(9, 0), NY) for d in weekly]


def build_frame(releases: list[dict[str, Any]], times: list[datetime]) -> AsOfFeatureFrame:
    by_series: dict[str, list[dict[str, Any]]] = {f: [] for f in FEATURES}
    for r in releases:
        by_series[r["series"]].append(r)
    cells: list[PanelCell] = []
    missing: dict[str, tuple[str, ...]] = {}
    prev: dict[str, str] = {}
    for t in times:
        absent = []
        for f in FEATURES:
            known = [r for r in by_series[f] if datetime.fromisoformat(r["release_at"]) <= t]
            if not known:
                absent.append(f)
                continue
            r = known[-1]
            avail = datetime.fromisoformat(r["release_at"])
            age = t - avail
            cells.append(
                PanelCell(
                    as_of=t,
                    feature_name=f,
                    kind=SourceKind.MACRO,
                    value=r["value"],
                    available_at=avail,
                    availability_precision=r["availability_precision"],
                    reference_start=date.fromisoformat(r["reference_start"]),
                    reference_end=date.fromisoformat(r["reference_end"]),
                    age_since_available=age,
                    age_since_reference_days=(
                        t.date() - date.fromisoformat(r["reference_end"])
                    ).days,
                    stale=age.total_seconds() / 86400.0 > STALE_AFTER_DAYS,
                    updated_since_previous=prev.get(f) not in (None, r["release_at"]),
                )
            )
            prev[f] = r["release_at"]
        if absent:
            missing[t.isoformat()] = tuple(absent)
    return AsOfFeatureFrame(decision_times=tuple(times), cells=tuple(cells), missing=missing)


def stage_features(cfg: DemoConfig, registry: ArtifactRegistry) -> ArtifactRecord:
    releases = _read_json(registry, cfg.artifact_id("data"), "macro_releases.json")
    frame = build_frame(releases, decision_times(cfg))
    files = {
        "frame.json": frame.model_dump_json().encode("utf-8"),
        "definitions.json": dump_json_bytes(
            {
                f: {
                    "input_series": f"synthetic {f} release",
                    "transformation": "level",
                    "units": "standardized index",
                    "seasonal_adjustment": "not_applicable",
                    "lag": "last released value",
                    "publication_availability": "release_at (exact, synthetic)",
                    "stale_after_days": STALE_AFTER_DAYS,
                }
                for f in FEATURES
            }
        ),
    }
    return registry.register(
        ArtifactKind.FEATURES,
        cfg.artifact_id("features"),
        files,
        created_at=DEMO_CREATED,
        snapshot_id=cfg.artifact_id("data"),
    )


def load_frame(cfg: DemoConfig, registry: ArtifactRegistry) -> AsOfFeatureFrame:
    if not registry.verify(cfg.artifact_id("features")):
        raise DemoError("features artifact failed hash verification")
    raw = registry.read_files(cfg.artifact_id("features"))["frame.json"]
    return AsOfFeatureFrame.model_validate_json(raw)


# --------------------------------------------------------------------------- regimes
def stage_regimes(cfg: DemoConfig, registry: ArtifactRegistry) -> ArtifactRecord:
    try:
        frame = load_frame(cfg, registry)
    except KeyError as exc:
        raise DemoError("features artifact not found; run `macrosignal features build`") from exc
    live: list[RegimeObservation] = []
    alignments: list[AlignmentResult] = []
    canonical: CanonicalStateSet | None = None
    for year in range(cfg.start.year, cfg.end.year):
        cutoff = datetime.combine(date(year, 12, 31), time(23, 59, 59), NY)
        fit_id = f"{cfg.tag}_hmm_{year}"
        fit = fit_hmm(
            frame, HmmConfig(features=FEATURES, n_states=2, seed=cfg.seed), cutoff, fit_id
        )
        if canonical is None:
            canonical = bootstrap_canonical(
                fit_id, FEATURES, fit.means_original, fit.means_std, fit.scaler.scales
            )
        res = align_states(fit_id, fit.means_original, canonical)
        alignments.append(res)
        if res.status is not AlignmentStatus.OK:
            continue
        canonical = roll_forward(canonical, res, fit.means_original)
        start = datetime.combine(date(year + 1, 1, 1), time(0, 0), NY)
        until = datetime.combine(date(year + 1, 12, 31), time(23, 59, 59), NY)
        live.extend(apply_alignment(fit.filtered_states(frame, start=start, until=until), res))
    diag = regime_diagnostics(live, alignments)
    files = {
        "regimes.json": dump_json_bytes(regime_view.regime_rows(live)),
        "refits.json": dump_json_bytes(regime_view.refit_rows(alignments)),
        **{f"{k}.json": dump_json_bytes(v) for k, v in regime_view.diagnostic_panels(diag).items()},
    }
    return registry.register(
        ArtifactKind.MODEL_FIT,
        cfg.artifact_id("regimes"),
        files,
        created_at=DEMO_CREATED,
        snapshot_id=cfg.artifact_id("data"),
        metadata={"model": "hmm", "n_states": 2, "refits": len(alignments)},
    )


# --------------------------------------------------------------------------- backtest
def research_run(cfg: DemoConfig) -> ResearchRun:
    snap = ResearchSnapshot.create(
        as_of=datetime.combine(cfg.end, time(21, 0), UTC),
        input_snapshot_ids=(cfg.artifact_id("data"),),
        config_hash=stable_hash(cfg.identity()),
        code_commit=cfg.code_commit,
        created_at=DEMO_CREATED,
    )
    configs = {
        "feature": ConfigRecord.from_content(
            "feature", "macrosignal.demo", {"features": list(FEATURES), "stale": STALE_AFTER_DAYS}
        ),
        "regime": ConfigRecord.from_content(
            "regime", "macrosignal.demo", {"model": "hmm", "n_states": 2, "refit": "yearly"}
        ),
        "signal": ConfigRecord.from_content(
            "signal",
            "macrosignal.demo",
            {"weights": {"regime": 0.5, "surprise": 0.25, "trend": 0.25}},
        ),
        "portfolio": ConfigRecord.from_content(
            "portfolio",
            "macrosignal.demo",
            {"static": {"SPY": 0.6, "TLT": 0.4}, "rebalance": "weekly"},
        ),
        "execution": ConfigRecord.from_content(
            "execution", "macrosignal.demo", synthetic_contract().model_dump(mode="json")
        ),
    }
    return ResearchRun.create(
        snapshot=snap,
        protocol_id="demo_free_research",
        protocol_version=DEMO_VERSION,
        configs=configs,
        search_registry_id=f"{cfg.tag}_search",
        seed=cfg.seed,
        code_commit=cfg.code_commit,
        created_at=DEMO_CREATED,
    )


def _costs(cfg: DemoConfig) -> CostModel:
    return CostModel.from_config(
        CostSpec(base_bps=cfg.base_cost_bps, stressed_bps=cfg.stressed_cost_bps)
    )


def run_backtest_suite(cfg: DemoConfig) -> tuple[SuiteResult, list[dict[str, Any]]]:
    m = cfg.market()
    zero = CashReturnSpec(mode=CashReturnMode.ZERO)
    sim = Simulator(
        contract=synthetic_contract(),
        resolver=m.resolver,
        returns=m.returns(),
        cash=cash_returns(zero, m.calendar, cfg.start, cfg.end),
        universe=m.universe,
        costs=_costs(cfg),
        constraints=WeightConstraints(),
        schedule=RebalanceSchedule(frequency="weekly"),
    )
    log: list[dict[str, Any]] = []
    members = [
        mem.model_copy(
            update={
                "strategy": audit_view.record_inputs(
                    mem.strategy, mem.name, log, {"market": cfg.artifact_id("data")}
                )
            }
        )
        for mem in standard_suite(
            m.components,
            ComponentWeights(regime=0.5, surprise=0.25, trend=0.25),
            StaticAllocationSpec(name="60_40", weights={"SPY": 0.6, "TLT": 0.4}),
            zero,
        )
    ]
    return run_suite(sim, members, cfg.start, cfg.end), log


def stage_backtest(
    cfg: DemoConfig, registry: ArtifactRegistry
) -> tuple[ResearchRun, ArtifactRecord]:
    for stage in ("data", "features", "regimes"):
        try:
            registry.get(cfg.artifact_id(stage))
        except KeyError as exc:
            raise DemoError(f"missing {stage} artifact; run the earlier pipeline stages") from exc
    run = research_run(cfg)
    suite, log = run_backtest_suite(cfg)
    m = cfg.market()
    _, record = write_backtest(
        registry,
        run,
        suite,
        contract=synthetic_contract(),
        costs=_costs(cfg),
        search_registry={"registry_id": run.search_registry_id},
        created_at=DEMO_CREATED,
    )
    panels = {
        audit_view.INPUT_PANEL: log,
        portfolio_view.DAILY_PANEL: portfolio_view.portfolio_daily_rows(suite),
        portfolio_view.UNIVERSE_PANEL: portfolio_view.universe_rows(m.universe, m.sessions),
    }
    registry.register(
        ArtifactKind.NORMALIZED,
        cfg.artifact_id("backtest_panels"),
        {f"{k}.json": dump_json_bytes(v) for k, v in panels.items()},
        created_at=DEMO_CREATED,
        run_id=run.run_id,
        snapshot_id=run.snapshot_id,
    )
    return run, record


# --------------------------------------------------------------------------- report
def surprise_records(releases: list[dict[str, Any]]) -> list[SurpriseRecord]:
    """Free-research forecast errors against the naive previous-release forecast."""
    out: list[SurpriseRecord] = []
    for f in FEATURES:
        rows = [r for r in releases if r["series"] == f]
        for prev, cur in zip([None, *rows[:-1]], rows, strict=True):
            rid = f"{f}-{cur['reference_end'][:7]}"
            base = {
                "release_id": rid,
                "release_family": f.upper(),
                "series_key": f,
                "feature_name": f"{f}__level",
                "mode": SurpriseMode.FORECAST_ERROR,
                "label": "forecast_error",
                "expectation_type": ExpectationType.MODEL_FORECAST,
                "release_at": cur["release_at"],
                "actual": cur["value"],
                "actual_available_at": cur["release_at"],
                "actual_stage": "initial",
                "units": "standardized index",
            }
            if prev is None:
                out.append(SurpriseRecord(status=SurpriseStatus.MISSING_EXPECTATION, **base))
                continue
            out.append(
                SurpriseRecord(
                    status=SurpriseStatus.COMPUTED,
                    expected=prev["value"],
                    expectation_provider="naive_previous_release",
                    expectation_available_at=prev["release_at"],
                    raw_surprise=cur["value"] - prev["value"],
                    **base,
                )
            )
    return out


def event_panels(
    cfg: DemoConfig, records: list[SurpriseRecord], regimes: list[dict[str, Any]]
) -> dict[str, list[dict[str, Any]]]:
    m = cfg.market()
    rets = {a: s.as_dict() for a, s in m.returns().items()}
    settings = EventStudySettings(min_sample=10, n_bootstrap=500, seed=cfg.seed)
    computed = [
        r for r in records if r.status is SurpriseStatus.COMPUTED and r.raw_surprise is not None
    ]
    diffs: dict[str, list[float]] = {}
    for r in computed:
        assert r.raw_surprise is not None
        diffs.setdefault(r.release_family, []).append(float(r.raw_surprise))
    sd = {fam: float(np.std(v, ddof=1)) for fam, v in diffs.items()}
    events: dict[str, dict[str, Any]] = {}
    windows: list[EventWindowReturn] = []
    sessions_by_month: dict[str, list[date]] = {}
    for r in computed:
        session = m.resolver.session_on_or_after(r.release_at.astimezone(NY).date())
        if session > cfg.end or session < cfg.start:
            continue
        prior = [x for x in regimes if x["as_of"] <= r.release_at.isoformat() and not x["ex_post"]]
        same_day = sessions_by_month.setdefault(session.isoformat(), [])
        same_day.append(session)
        assert r.raw_surprise is not None
        events[r.release_id] = {
            "release_family": r.release_family,
            "event_time": r.release_at.isoformat(),
            "event_time_precision": "exact_timestamp",
            "release_stage": "initial",
            "surprise_z": r.raw_surprise / sd[r.release_family] if sd[r.release_family] else None,
            "regime": prior[-1]["canonical_state"] if prior else None,
            "contaminated": True,  # growth and inflation are released together
        }
        for a in ("SPY", "TLT"):
            ret = rets[a].get(session)
            windows.append(
                EventWindowReturn(
                    release_id=r.release_id,
                    asset_id=a,
                    window=DailyWindow.RELEASE_DAY,
                    price_field=PriceField.ADJUSTED_CLOSE,
                    adjustment_policy=AdjustmentPolicy.SPLIT_AND_DIVIDEND_ADJUSTED,
                    status=WindowStatus.OK if ret is not None else WindowStatus.MISSING_PRICE,
                    start_session=m.resolver.previous_session(session),
                    end_session=session,
                    simple_return=ret,
                    contains_reaction=True,
                )
            )
    rows = event_view.window_rows(windows, events)
    contaminated_policy = settings.model_copy(update={"exclude_contaminated": False})
    return {
        event_view.META_PANEL: [
            event_view.meta_row(
                frequency="daily",
                price_convention="adjusted close to adjusted close",
                settings=contaminated_policy,
            )
        ],
        event_view.WINDOW_PANEL: rows,
        event_view.STATS_PANEL: event_view.stats_rows(rows, contaminated_policy),
    }


def _search(cfg: DemoConfig, run: ResearchRun, suite: SuiteResult) -> SearchRegistry:
    reg = SearchRegistry(
        run.search_registry_id, selection_metric="sharpe_gross", created_at=DEMO_CREATED
    )
    ids = {}
    for row in suite.rows:
        if row.kind == "benchmark":
            continue
        ids[row.name] = reg.register(
            "suite_member",
            {"member": row.name},
            {"member": "signal_weight"},
            registered_at=DEMO_CREATED,
        )
    for name, vid in ids.items():
        res = suite.results[name]
        val = [p.gross_return for p in res.returns if p.session <= cfg.validation_end]
        sr = (np.mean(val) / np.std(val, ddof=1)) * math.sqrt(252) if len(val) > 2 else None
        reg.record(
            vid, "validation", float(sr) if sr is not None else None, recorded_at=DEMO_CREATED
        )
    frozen = DEMO_CREATED + timedelta(seconds=1)
    reg.freeze_selection(frozen_at=frozen, rationale="best validation gross Sharpe (2019-2021)")
    for name, vid in ids.items():
        test = [
            p.gross_return for p in suite.results[name].returns if p.session > cfg.validation_end
        ]
        if len(test) > 2:
            test_sr = float(np.mean(test) / np.std(test, ddof=1) * math.sqrt(252))
            reg.record_test(vid, test_sr, recorded_at=frozen + timedelta(seconds=1))
    return reg


def stage_report(cfg: DemoConfig, registry: ArtifactRegistry) -> dict[str, Any]:
    run = research_run(cfg)
    try:
        registry.get(run.run_id)
        panels_raw = registry.read_files(cfg.artifact_id("backtest_panels"))
    except KeyError as exc:
        raise DemoError("backtest artifacts not found; run `macrosignal backtest run`") from exc
    if not (registry.verify(run.run_id) and registry.verify(cfg.artifact_id("backtest_panels"))):
        raise DemoError("backtest artifacts failed hash verification")
    releases = _read_json(registry, cfg.artifact_id("data"), "macro_releases.json")
    regimes = _read_json(registry, cfg.artifact_id("regimes"), "regimes.json")
    frame = load_frame(cfg, registry)
    suite, _ = run_backtest_suite(cfg)  # deterministic; verified against the stored artifact below
    stored = json.loads(registry.read_files(run.run_id)["tables/summary.json"])
    if [r["final_nav_gross"] for r in stored] != [r.final_nav_gross for r in suite.rows]:
        raise DemoError("re-simulated suite does not match the stored backtest artifact")
    records = surprise_records(releases)
    panels: dict[str, list[dict[str, Any]]] = {
        k.removesuffix(".json"): json.loads(v) for k, v in panels_raw.items()
    }
    panels[macro_view.PANEL] = macro_view.macro_snapshot_rows(frame)
    panels[release_view.PANEL] = release_view.release_rows(records)
    panels[regime_view.PANEL] = regimes
    for name in ("refits", regime_view.TRANSITION_PANEL, regime_view.STATE_PANEL):
        key = regime_view.REFIT_PANEL if name == "refits" else name
        panels[key] = _read_json(registry, cfg.artifact_id("regimes"), f"{name}.json")
    panels.update(event_panels(cfg, records, regimes))

    m = cfg.market()
    rf = risk_free_returns(RISK_FREE, m.calendar, cfg.start, cfg.end)
    metrics = {
        name: strategy_metrics(res, rf, RISK_FREE).net["base"].model_dump(mode="json")
        for name, res in suite.results.items()
    }
    gross = {
        name: strategy_metrics(res, rf, RISK_FREE).gross.model_dump(mode="json")
        for name, res in suite.results.items()
    }
    search = _search(cfg, run, suite)
    disclosure = selection_disclosure(search)
    cols = ("cagr", "ann_vol", "sharpe", "max_drawdown")
    stats = panels[event_view.STATS_PANEL]
    findings = [
        Finding(
            section=ReportSection.EVENT_STUDIES,
            title=f"{r['release_family']} {r['surprise_bucket']} on {r['asset_id']}",
            outcome="null"
            if r["ci_low"] is None or r["ci_low"] <= 0 <= r["ci_high"]
            else "positive",
            statement="release-day return; synthetic data, overlapping releases not excluded",
            estimate=r["mean"],
            ci_low=r["ci_low"],
            ci_high=r["ci_high"],
            n=r["n"],
        )
        for r in stats
        if not r["small_sample"]
    ]
    best = max(metrics, key=lambda k: metrics[k]["sharpe"] or -9)
    findings.append(
        Finding(
            section=ReportSection.BACKTESTS,
            title="Strategy ranking",
            outcome="inconclusive",
            statement=f"highest net Sharpe: {best}; synthetic market, no economic claim",
        )
    )
    tables = (
        ReportTable(
            name="data_inputs",
            section=ReportSection.DATA_INTEGRITY,
            title="Inputs",
            columns=("artifact", "kind", "content_hash"),
            rows=tuple(
                {
                    "artifact": a,
                    "kind": registry.get(a).kind.value,
                    "content_hash": registry.get(a).content_hash,
                }
                for a in (cfg.artifact_id(s) for s in ("data", "features", "regimes"))
            ),
        ),
        ReportTable(
            name="regime_states",
            section=ReportSection.REGIMES,
            title="Regime state diagnostics",
            columns=("state", "occupancy", "n_spells", "mean_duration", "rare", "unstable"),
            rows=tuple(panels[regime_view.STATE_PANEL]),
        ),
        metrics_table(
            "backtest_net", ReportSection.BACKTESTS, "Net performance (base costs)", metrics, cols
        ),
        metrics_table("backtest_gross", ReportSection.BACKTESTS, "Gross performance", gross, cols),
        ReportTable(
            name="cost_scenarios",
            section=ReportSection.ROBUSTNESS,
            title="Final NAV by cost scenario",
            columns=("name", "final_nav_gross", "final_nav_net_base", "final_nav_net_stressed"),
            rows=tuple(
                {
                    "name": r.name,
                    "final_nav_gross": r.final_nav_gross,
                    "final_nav_net_base": r.final_nav_net["base"],
                    "final_nav_net_stressed": r.final_nav_net["stressed"],
                }
                for r in suite.rows
            ),
        ),
    )
    inputs = ReportInputs(
        title="MacroSignal free-research demo (synthetic data)",
        run=run,
        created_at=DEMO_CREATED,
        sources=(
            SourceProvenance(
                source="synthetic",
                series_id="growth, inflation, SPY/TLT/GLD-like prices",
                snapshot_id=cfg.artifact_id("data"),
                availability_precision="exact_timestamp",
                license_note="generated; not real data",
            ),
        ),
        pit_checks=(
            PitCheck(name="availability_gate", passed=True, detail="enforced by the simulator"),
            PitCheck(
                name="regime_fit_history_only",
                passed=all(r["fit_cutoff"] <= r["as_of"] for r in regimes),
                detail="yearly refits, filtered probabilities",
            ),
            PitCheck(
                name="feature_availability",
                passed=all(c.available_at <= c.as_of for c in frame.cells),
                detail=f"{len(frame.cells)} cells",
            ),
        ),
        tables=tables,
        findings=tuple(findings),
        limitations=(
            "All data are synthetic; results carry no economic meaning.",
            "Surprises are forecast errors against a naive previous-release forecast, not market "
            "surprises (no consensus data in free-research mode).",
            "Growth and inflation are released together, so every event is contaminated.",
        ),
        selection=disclosure,
        search_registry_hash=search.registry_hash,
    )
    with tempfile.TemporaryDirectory() as tmp:
        man = build_report(inputs, Path(tmp))
        files = {
            p.relative_to(tmp).as_posix(): p.read_bytes()
            for p in sorted(Path(tmp).rglob("*"))
            if p.is_file()
        }
    report = registry.register(
        ArtifactKind.REPORT,
        f"{run.run_id}.report",
        files,
        created_at=DEMO_CREATED,
        run_id=run.run_id,
        snapshot_id=run.snapshot_id,
        metadata={"report_hash": man.report_hash},
    )
    panels["search_registry"] = [search.to_record()]
    write_dashboard_bundle(registry, run, panels, created_at=DEMO_CREATED)
    return {
        "run_id": run.run_id,
        "report_hash": man.report_hash,
        "report_dir": str(registry.path_of(report)),
        "selected": search.selection.variant_id if search.selection else None,
        "panels": sorted(panels),
    }


def run_demo(cfg: DemoConfig, registry: ArtifactRegistry) -> dict[str, Any]:
    stage_data(cfg, registry)
    stage_features(cfg, registry)
    stage_regimes(cfg, registry)
    stage_backtest(cfg, registry)
    return stage_report(cfg, registry)
