"""Walk-forward fitting / prediction engines (expanding and rolling windows).

The engine walks a :class:`SplitPlan` fold by fold.  For each fold it

1. fits the configured transforms / model on the **training** window and
   predicts every decision time of the **validation** window (if any);
2. refits on training + validation (the fold's ``fit_cutoff``) and predicts
   every decision time of the **test** window.

Refits happen only at these allowed refit times (fold boundaries, at the close
of the last session of the fit window).  Fitting and prediction never see
future data *by construction*: the callables receive a :class:`HistoryView`
holding only rows whose ``available_at`` is inside the allowed bounds - rows
after the fit cutoff (for fitting) or after the decision time (for prediction)
are simply not in the view, and asking a view for a later time raises
:class:`FutureAccessError`.

:class:`RollingWalkForwardEngine` (Task 6.4) runs ``rolling`` plans: every fit
uses a fixed-length window ending at its cutoff - the fold's training window
for the validation fit, and the same length shifted to end at ``fit_cutoff``
for the test refit.  Rows older than the window start are dropped
deterministically (counted in ``n_rows_dropped_before_window``) and rows after
the cutoff are never visible.

The refit schedule is explicit: :meth:`WalkForwardEngine.refit_schedule`
lists every ``(fit_id, window start, window end, cutoff)`` before anything is
fitted.

Every fit is recorded as a :class:`FitRecord` (fit id, fold, segment, window
type, window bounds, cutoff, number of rows) and every prediction as a
:class:`PredictionRecord` carrying the fit id and cutoff it used.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Generic, Literal, TypeVar

from pydantic import AwareDatetime, BaseModel, ConfigDict

from macrosignal.backtest.sessions import SessionResolver
from macrosignal.backtest.splits import ChronoSplit, DateRange, SplitPlan
from macrosignal.domain.manifest import stable_hash

M = TypeVar("M")


class FutureAccessError(RuntimeError):
    """A fit or prediction asked for data beyond its allowed bound."""


@dataclass(frozen=True)
class TimedRow:
    """One input row and the instant it became available."""

    available_at: datetime
    payload: Any


class HistoryView:
    """Read-only rows with ``start <= available_at <= bound`` (start optional)."""

    def __init__(
        self, rows: Sequence[TimedRow], bound: datetime, start: datetime | None = None
    ) -> None:
        self.bound = bound
        self.start = start
        self._rows = tuple(
            r
            for r in rows
            if r.available_at <= bound and (start is None or r.available_at >= start)
        )

    def __len__(self) -> int:
        return len(self._rows)

    @property
    def rows(self) -> tuple[TimedRow, ...]:
        return self._rows

    def until(self, t: datetime) -> tuple[TimedRow, ...]:
        if t > self.bound:
            raise FutureAccessError(f"requested data up to {t}, view ends at {self.bound}")
        return tuple(r for r in self._rows if r.available_at <= t)

    def payloads(self) -> list[Any]:
        return [r.payload for r in self._rows]


Segment = Literal["validation", "test"]


class FitRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    fit_id: str
    fold: int
    segment: Segment
    window: Literal["expanding", "rolling"]
    train_start: date
    train_end: date
    cutoff: AwareDatetime
    n_rows: int
    n_rows_dropped_before_window: int = 0


class PredictionRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    fold: int
    segment: Segment
    session: date
    decision_time: AwareDatetime
    fit_id: str
    fit_cutoff: AwareDatetime
    value: Any


class WalkForwardResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    plan_hash: str
    fits: tuple[FitRecord, ...]
    predictions: tuple[PredictionRecord, ...]

    @property
    def result_hash(self) -> str:
        return stable_hash(self.model_dump(mode="json"))

    def segment(self, segment: Segment) -> list[PredictionRecord]:
        return [p for p in self.predictions if p.segment == segment]


FitFn = Callable[[HistoryView, datetime, str], M]
PredictFn = Callable[[M, HistoryView, datetime], Any]


class WalkForwardEngine(Generic[M]):
    """Run ``fit`` / ``predict`` callables over the folds of an expanding split plan."""

    window: Literal["expanding", "rolling"] = "expanding"

    def __init__(
        self,
        plan: SplitPlan,
        resolver: SessionResolver,
        fit: FitFn[M],
        predict: PredictFn[M],
        *,
        fit_id_prefix: str = "wf",
        decision_time: Callable[[date], datetime] | None = None,
    ) -> None:
        if plan.window != self.window:
            raise ValueError(
                f"{type(self).__name__} runs {self.window} plans, got a {plan.window} plan"
            )
        self.plan = plan
        self.resolver = resolver
        self.fit = fit
        self.predict = predict
        self.prefix = fit_id_prefix
        self.decision_time = decision_time or resolver.close_time

    def _window_start(self, fold: ChronoSplit, fit_end: date) -> date:
        return fold.train.start

    def refit_schedule(self) -> list[tuple[str, date, date, datetime]]:
        out: list[tuple[str, date, date, datetime]] = []
        for fold in self.plan.folds:
            ends: list[tuple[Segment, date]] = []
            if fold.validation is not None:
                ends.append(("validation", fold.train.end))
            ends.append(("test", fold.fit_cutoff))
            for segment, end in ends:
                out.append(
                    (
                        self._fit_id(fold, segment, end),
                        self._window_start(fold, end),
                        end,
                        self.resolver.close_time(end),
                    )
                )
        return out

    def _fit_id(self, fold: ChronoSplit, segment: Segment, fit_end: date) -> str:
        return f"{self.prefix}-f{fold.fold:03d}-{segment}-{fit_end:%Y%m%d}"

    def _fit(
        self, rows: Sequence[TimedRow], fold: ChronoSplit, segment: Segment, fit_end: date
    ) -> tuple[Any, FitRecord]:
        cutoff = self.resolver.close_time(fit_end)
        start_day = self._window_start(fold, fit_end)
        start = self.resolver.open_time(start_day).replace(hour=0, minute=0)
        view = HistoryView(rows, cutoff, start)
        dropped = sum(1 for r in rows if r.available_at < start)
        fit_id = self._fit_id(fold, segment, fit_end)
        model = self.fit(view, cutoff, fit_id)
        record = FitRecord(
            fit_id=fit_id,
            fold=fold.fold,
            segment=segment,
            window=self.plan.window,
            train_start=start_day,
            train_end=fit_end,
            cutoff=cutoff,
            n_rows=len(view),
            n_rows_dropped_before_window=dropped,
        )
        return model, record

    def _predict(
        self,
        rows: Sequence[TimedRow],
        model: Any,
        record: FitRecord,
        fold: ChronoSplit,
        segment: Segment,
        span: DateRange,
    ) -> list[PredictionRecord]:
        out: list[PredictionRecord] = []
        for day in self.resolver.sessions(span.start, span.end):
            t = self.decision_time(day)
            if t <= record.cutoff:
                raise FutureAccessError(f"decision {t} is not after fit cutoff {record.cutoff}")
            view = HistoryView(rows, t)
            out.append(
                PredictionRecord(
                    fold=fold.fold,
                    segment=segment,
                    session=day,
                    decision_time=t,
                    fit_id=record.fit_id,
                    fit_cutoff=record.cutoff,
                    value=self.predict(model, view, t),
                )
            )
        return out

    def run(self, rows: Iterable[TimedRow]) -> WalkForwardResult:
        ordered = sorted(rows, key=lambda r: r.available_at)
        fits: list[FitRecord] = []
        preds: list[PredictionRecord] = []
        for fold in self.plan.folds:
            if fold.validation is not None:
                model, rec = self._fit(ordered, fold, "validation", fold.train.end)
                fits.append(rec)
                preds.extend(
                    self._predict(ordered, model, rec, fold, "validation", fold.validation)
                )
            model, rec = self._fit(ordered, fold, "test", fold.fit_cutoff)
            fits.append(rec)
            preds.extend(self._predict(ordered, model, rec, fold, "test", fold.test))
        return WalkForwardResult(
            plan_hash=self.plan.plan_hash, fits=tuple(fits), predictions=tuple(preds)
        )


class RollingWalkForwardEngine(WalkForwardEngine[M]):
    """Fixed-length training windows ending at each allowed refit time."""

    window: Literal["expanding", "rolling"] = "rolling"

    def _window_start(self, fold: ChronoSplit, fit_end: date) -> date:
        length = fold.train.end - fold.train.start
        return self.resolver.session_on_or_after(fit_end - length)
