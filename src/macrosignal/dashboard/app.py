"""MacroSignal Streamlit dashboard (task 8.1 foundation).

Run with::

    streamlit run src/macrosignal/dashboard/app.py
    # or: macrosignal dashboard

The app is **read-only**: it lists completed runs from the artifact registry under the configured
``data_dir`` / ``reports_dir`` (``MACROSIGNAL_DATA_DIR`` / ``MACROSIGNAL_REPORTS_DIR``), lets the
user pick one run and renders pages from that run's verified artifacts.  It never fetches data,
never recomputes research and never writes files.  Pages are registered in :data:`PAGES`.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import streamlit as st

from macrosignal.artifacts import ArtifactRegistry
from macrosignal.config.settings import Settings
from macrosignal.dashboard import (
    audit_view,
    curve_view,
    event_view,
    macro_view,
    portfolio_view,
    regime_view,
    release_view,
)
from macrosignal.dashboard.store import LoadedRun, RunStore

PageFn = Callable[[Any, LoadedRun], None]


def page_overview(ui: Any, run: LoadedRun) -> None:
    meta = run.metadata()
    ui.subheader("Run metadata")
    if meta["integrity_ok"]:
        ui.success("All run artifacts match their registered content hashes.")
    else:
        ui.error("Integrity check FAILED for at least one artifact; its content is not shown.")
    ui.json({k: v for k, v in meta.items() if k != "artifacts"})
    ui.subheader("Artifacts")
    ui.dataframe(meta["artifacts"])


PAGES: dict[str, PageFn] = {
    "Overview": page_overview,
    "Macro snapshot": macro_view.render,
    "Releases & surprises": release_view.render,
    "Yield curve & transformations": curve_view.render,
    "Regimes": regime_view.render,
    "Event study": event_view.render,
    "Portfolio & backtest": portfolio_view.render,
    "Decision audit": audit_view.render,
}


def store_from_settings(settings: Settings | None = None) -> RunStore:
    s = settings or Settings()
    return RunStore(ArtifactRegistry(s.data_dir, s.reports_dir))


def main(store: RunStore | None = None) -> None:
    st.set_page_config(page_title="MacroSignal", layout="wide")
    st.title("MacroSignal research dashboard")
    st.caption("Read-only view of completed, immutable research runs.")
    store = store or store_from_settings()
    runs = store.list_runs()
    if not runs:
        st.info("No completed runs found. Build one with `macrosignal demo`.")
        return
    labels = {
        f"{r.run_id} ({r.created_at:%Y-%m-%d %H:%M})"
        + ("" if r.integrity_ok else " INTEGRITY FAIL"): r
        for r in runs
    }
    choice = st.sidebar.selectbox("Run", list(labels))
    page = st.sidebar.radio("Page", list(PAGES))
    run = store.load(labels[choice].run_id)
    PAGES[page](st, run)


if __name__ == "__main__":
    main()
