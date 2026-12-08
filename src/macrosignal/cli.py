"""MacroSignal command-line entry point.

Commands::

    macrosignal validate                       repository integrity checks
    macrosignal config validate <research.yaml>
    macrosignal data build [--source synthetic|fred]
    macrosignal features build                 point-in-time ragged-edge feature frame
    macrosignal regimes fit                    walk-forward HMM refits, aligned, filtered
    macrosignal backtest run                   ablation suite + backtest artifact
    macrosignal report build                   research report + dashboard bundle
    macrosignal demo                           all of the above, offline (free-research mode)
    macrosignal dashboard                      read-only Streamlit dashboard

The pipeline stages run on the offline, synthetic free-research dataset of
:mod:`macrosignal.demo`; ``data build --source fred`` fetches real FRED/ALFRED initial releases
and requires an API key.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

import typer

app = typer.Typer(help="MacroSignal research CLI")
config_app = typer.Typer(help="Inspect and validate configuration files.")
app.add_typer(config_app, name="config")
data_app = typer.Typer(help="Build raw / normalized data artifacts.")
features_app = typer.Typer(help="Build point-in-time feature frames.")
regimes_app = typer.Typer(help="Fit walk-forward regime models.")
backtest_app = typer.Typer(help="Run walk-forward backtests.")
report_app = typer.Typer(help="Build research reports and dashboard bundles.")
app.add_typer(data_app, name="data")
app.add_typer(features_app, name="features")
app.add_typer(regimes_app, name="regimes")
app.add_typer(backtest_app, name="backtest")
app.add_typer(report_app, name="report")

SeedOpt = Annotated[int, typer.Option(help="Seed of the synthetic free-research dataset.")]


def _registry():  # type: ignore[no-untyped-def]
    from macrosignal.artifacts import ArtifactRegistry
    from macrosignal.config.settings import Settings

    s = Settings()
    return ArtifactRegistry(s.data_dir, s.reports_dir)


def _cfg(seed: int):  # type: ignore[no-untyped-def]
    from macrosignal.demo import DemoConfig, git_commit

    return DemoConfig(seed=seed, code_commit=git_commit())


def _stage(fn_name: str, seed: int) -> Any:
    from macrosignal import demo

    try:
        return getattr(demo, fn_name)(_cfg(seed), _registry())
    except demo.DemoError as exc:
        typer.echo(f"ERROR: {exc}", err=True)
        raise typer.Exit(code=1) from exc


@data_app.command("build")
def data_build(
    source: Annotated[str, typer.Option(help="synthetic (offline) or fred (needs API key)")] = (
        "synthetic"
    ),
    series: Annotated[
        list[str] | None, typer.Option(help="FRED series ids (with --source fred)")
    ] = None,
    seed: SeedOpt = 11,
) -> None:
    """Build data artifacts: the synthetic demo snapshot or real FRED initial releases."""
    if source == "synthetic":
        rec = _stage("stage_data", seed)
        typer.echo(f"OK: synthetic data snapshot {rec.artifact_id}")
        return
    if source != "fred":
        typer.echo(f"ERROR: unknown source {source!r} (use synthetic or fred)", err=True)
        raise typer.Exit(code=2)
    from macrosignal.config.settings import Settings
    from macrosignal.data.build import MISSING_KEY_MESSAGE, build_fred_data

    settings = Settings()
    if settings.fred_api_key is None:
        typer.echo(f"ERROR: {MISSING_KEY_MESSAGE}", err=True)
        raise typer.Exit(code=2)
    if not series:
        typer.echo("ERROR: pass at least one --series with --source fred", err=True)
        raise typer.Exit(code=2)
    for rec in build_fred_data(_registry(), settings.fred_api_key, series):
        typer.echo(f"OK: {rec.artifact_id} ({rec.metadata.get('n_observations')} observations)")


@features_app.command("build")
def features_build(seed: SeedOpt = 11) -> None:
    """Build the weekly point-in-time ragged-edge feature frame from the data snapshot."""
    rec = _stage("stage_features", seed)
    typer.echo(f"OK: feature frame {rec.artifact_id}")


@regimes_app.command("fit")
def regimes_fit(seed: SeedOpt = 11) -> None:
    """Yearly walk-forward HMM refits on history only, aligned, filtered probabilities."""
    rec = _stage("stage_regimes", seed)
    typer.echo(f"OK: regime fits {rec.artifact_id}")


@backtest_app.command("run")
def backtest_run(seed: SeedOpt = 11) -> None:
    """Run the ablation suite and write the backtest artifact."""
    out = _stage("stage_backtest", seed)
    typer.echo(f"OK: backtest {out[1].artifact_id} (run {out[0].run_id})")


@report_app.command("build")
def report_build(seed: SeedOpt = 11) -> None:
    """Build the research report and the dashboard bundle."""
    out = _stage("stage_report", seed)
    typer.echo(f"OK: report {out['report_dir']} (hash {out['report_hash']})")


@app.command()
def demo(seed: SeedOpt = 11) -> None:
    """Run the whole offline free-research pipeline (synthetic data, no API keys)."""
    out = _stage("run_demo", seed)
    typer.echo(f"OK: run {out['run_id']}")
    typer.echo(f"report: {out['report_dir']}/report.md")
    typer.echo("dashboard: macrosignal dashboard")


@app.command()
def dashboard() -> None:
    """Launch the read-only Streamlit dashboard."""
    import subprocess
    import sys

    from macrosignal.dashboard import app as dash_app

    raise typer.Exit(
        code=subprocess.call([sys.executable, "-m", "streamlit", "run", dash_app.__file__])
    )


@app.command()
def version() -> None:
    """Print the MacroSignal package version."""
    from macrosignal import __version__

    typer.echo(__version__)


@app.command()
def status() -> None:
    """Confirm that the bootstrap CLI is available."""
    typer.echo("MacroSignal bootstrap is ready. Follow docs/PROJECT_PHASES_AND_TASKS.md.")


@app.command("validate")
def validate_repository(
    root: Annotated[
        Path | None, typer.Option(help="Project root (default: nearest pyproject.toml).")
    ] = None,
) -> None:
    """Run repository integrity checks; exits non-zero on blocking failures."""
    from macrosignal.config import find_project_root
    from macrosignal.validation import main

    project_root = root.resolve() if root else find_project_root(Path.cwd())
    code = main(project_root, out=typer.echo)
    if code:
        raise typer.Exit(code=code)


@config_app.command("validate")
def config_validate(
    path: Annotated[
        Path, typer.Argument(help="Research config, e.g. configs/research/demo_daily.yaml")
    ],
) -> None:
    """Validate a research config and every config file it references."""
    from macrosignal.config import ConfigError, load_research_config

    try:
        resolved = load_research_config(path)
    except ConfigError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc

    typer.echo(f"OK: {resolved.config.kind} config '{resolved.config.name}'")
    for field, ref in resolved.references.items():
        typer.echo(f"  {field}: {ref.relative_to(resolved.project_root).as_posix()}")


if __name__ == "__main__":
    app()
