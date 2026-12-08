"""Subperiod and crisis / non-crisis robustness.

Partitions are **pre-specified** in a versioned config
(``configs/evaluation/subperiods_v1.yaml``): calendar subperiods and named crisis
windows, with a ``registered_at`` timestamp and a content hash recorded in
every output.  :func:`subperiod_analysis` refuses partitions registered after
the analysis' ``frozen_before`` time (e.g. before the test period was first
read), so partitions cannot be moved after seeing results.

For each subperiod, each crisis episode, and the pooled ``crisis`` /
``non_crisis`` partition it reports sessions, annualized return and
volatility, Sharpe (over the declared risk-free series), max drawdown and the
share of the total log return earned there.  Concentration diagnostics: the
largest share from one calendar year and from one crisis episode, the
full-sample annualized return excluding the best year, and a
``concentrated`` flag when one year or episode contributes more than
``concentration_threshold`` (default 50%) of a positive total.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import date, datetime
from pathlib import Path

import numpy as np
import yaml
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from macrosignal.domain.manifest import stable_hash
from macrosignal.evaluation.metrics import MetricsError, drawdown_series


class NamedWindow(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    start: date
    end: date

    @model_validator(mode="after")
    def _check(self) -> NamedWindow:
        if self.end < self.start:
            raise ValueError(f"{self.name}: end before start")
        return self


class SubperiodSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: str = Field(pattern="^subperiods$")
    name: str
    registered_at: AwareDatetime
    subperiods: tuple[NamedWindow, ...]
    crises: tuple[NamedWindow, ...]

    @model_validator(mode="after")
    def _check(self) -> SubperiodSpec:
        for group in (self.subperiods, self.crises):
            names = [w.name for w in group]
            if len(set(names)) != len(names):
                raise ValueError("window names must be unique")
            ordered = sorted(group, key=lambda w: w.start)
            for a, b in zip(ordered, ordered[1:], strict=False):
                if b.start <= a.end:
                    raise ValueError(f"windows {a.name} and {b.name} overlap")
        return self

    @property
    def spec_hash(self) -> str:
        return stable_hash(self.model_dump(mode="json"))

    @classmethod
    def load(cls, path: Path | str) -> SubperiodSpec:
        return cls.model_validate(yaml.safe_load(Path(path).read_text("utf-8")))


class WindowStats(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str
    group: str
    n_sessions: int
    ann_return: float | None
    ann_vol: float | None
    sharpe: float | None
    max_drawdown: float | None
    log_return_share: float | None


class SubperiodReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    spec_name: str
    spec_hash: str
    registered_at: AwareDatetime
    windows: tuple[WindowStats, ...]
    best_year: int
    best_year_share: float | None
    best_episode: str | None
    best_episode_share: float | None
    ann_return_ex_best_year: float
    concentrated: bool


def _stats(
    name: str,
    group: str,
    days: list[date],
    r: Mapping[date, float],
    rf: Mapping[date, float],
    total_log: float,
    ppy: int,
) -> WindowStats:
    if not days:
        return WindowStats(
            name=name,
            group=group,
            n_sessions=0,
            ann_return=None,
            ann_vol=None,
            sharpe=None,
            max_drawdown=None,
            log_return_share=None,
        )
    x = np.array([r[d] for d in days])
    ex = x - np.array([rf[d] for d in days])
    sd = float(ex.std(ddof=1)) if len(x) > 1 else 0.0
    return WindowStats(
        name=name,
        group=group,
        n_sessions=len(days),
        ann_return=float(x.mean() * ppy),
        ann_vol=float(x.std(ddof=1) * math.sqrt(ppy)) if len(x) > 1 else None,
        sharpe=float(ex.mean() / sd * math.sqrt(ppy)) if sd > 0 else None,
        max_drawdown=float(min(drawdown_series(list(x)) + [0.0])),
        log_return_share=float(np.sum(np.log1p(x)) / total_log) if total_log else None,
    )


def subperiod_analysis(
    returns: Mapping[date, float],
    risk_free: Mapping[date, float],
    spec: SubperiodSpec,
    *,
    frozen_before: datetime,
    concentration_threshold: float = 0.5,
    periods_per_year: int = 252,
) -> SubperiodReport:
    if spec.registered_at > frozen_before:
        raise MetricsError(
            f"partitions {spec.name} registered {spec.registered_at.isoformat()} after "
            f"{frozen_before.isoformat()}; they must be fixed before reading results"
        )
    days = sorted(returns)
    if any(d not in risk_free for d in days):
        raise MetricsError("risk-free return missing for some sessions")
    total_log = float(sum(math.log1p(returns[d]) for d in days))
    ppy = periods_per_year
    out: list[WindowStats] = []
    for w in spec.subperiods:
        sel = [d for d in days if w.start <= d <= w.end]
        out.append(_stats(w.name, "subperiod", sel, returns, risk_free, total_log, ppy))
    episode_share: dict[str, float] = {}
    in_crisis: set[date] = set()
    for w in spec.crises:
        sel = [d for d in days if w.start <= d <= w.end]
        in_crisis.update(sel)
        st = _stats(w.name, "crisis_episode", sel, returns, risk_free, total_log, ppy)
        out.append(st)
        if st.log_return_share is not None and sel:
            episode_share[w.name] = st.log_return_share
    out.append(
        _stats(
            "crisis",
            "partition",
            [d for d in days if d in in_crisis],
            returns,
            risk_free,
            total_log,
            ppy,
        )
    )
    out.append(
        _stats(
            "non_crisis",
            "partition",
            [d for d in days if d not in in_crisis],
            returns,
            risk_free,
            total_log,
            ppy,
        )
    )
    by_year: dict[int, float] = {}
    for d in days:
        by_year[d.year] = by_year.get(d.year, 0.0) + math.log1p(returns[d])
    best_year = max(by_year, key=lambda y: by_year[y])
    year_share = by_year[best_year] / total_log if total_log else None
    best_ep = max(episode_share, key=lambda k: episode_share[k]) if episode_share else None
    ep_share = episode_share[best_ep] if best_ep else None
    ex_days = [d for d in days if d.year != best_year]
    ex_ann = float(np.mean([returns[d] for d in ex_days]) * ppy) if ex_days else 0.0
    concentrated = total_log > 0 and any(
        s is not None and s > concentration_threshold for s in (year_share, ep_share)
    )
    return SubperiodReport(
        spec_name=spec.name,
        spec_hash=spec.spec_hash,
        registered_at=spec.registered_at,
        windows=tuple(out),
        best_year=best_year,
        best_year_share=year_share,
        best_episode=best_ep,
        best_episode_share=ep_share,
        ann_return_ex_best_year=ex_ann,
        concentrated=bool(concentrated),
    )
