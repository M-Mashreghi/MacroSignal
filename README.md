
# MacroSignal — Point-in-Time Macro Regime & Cross-Asset Strategy Engine

MacroSignal is a practical quant-macro research platform for studying whether
information **actually available to the market at the time** can identify useful
macro states and improve cross-asset research or allocation.

The project is designed around a hard constraint:

> A good backtest is impossible if chronology is wrong.

## What the Finished Project Does

```text
Official Macro Sources
        ↓
Raw Versioned Snapshots
        ↓
Availability Resolver
        ↓
Point-in-Time / Vintage Store
        ↓
Ragged-Edge Macro Panel
        ↓
Expectations / Forecasts
        ↓
Surprises / Forecast Errors
        ↓
Macro Regime Models
        ↓
Cross-Asset Event Studies
        ↓
Signals + Decay
        ↓
Portfolio Construction
        ↓
Walk-Forward Execution
        ↓
Robustness / Statistics
        ↓
Dashboard + Decision Audit
```

## Practical v1 Scope

- United States macro
- daily cross-asset research
- monthly / quarterly macro releases
- official release calendars
- official or archived macro vintages
- daily ETF / index proxies for the demo
- transparent regime models
- simple portfolio methods
- Streamlit dashboard
- no live trading

## Primary Data Sources

### Macro and release timing
- FRED / ALFRED
- BLS
- BEA
- Federal Reserve / FOMC calendar
- U.S. Treasury

### Market data
A provider interface is used so the demo source can later be replaced by an
institutional source.

## Two Expectation Modes

### Market Surprise Mode

```text
Initial Actual - Pre-release Consensus
```

Requires a valid historical consensus record available before release.

### Free Research Mode

```text
Initial Actual - Pre-release Model Forecast
```

This output is called **forecast error**, not market surprise.

## Important v3 Improvements

### Availability precision
ALFRED/FRED real-time metadata are often date-level, while official release
calendars may provide exact times.

MacroSignal therefore tracks whether availability is:
- exact timestamp,
- release date only,
- inferred end-of-day,
- provider timestamp,
- unknown.

### Ragged-edge macro state
GDP, CPI, payrolls, PCE, and rates are not equally fresh on a given day.

MacroSignal tracks:
- feature age,
- staleness,
- last availability,
- reference-period age.

### Stable regime identities
HMM/GMM state numbers can permute between walk-forward refits.

MacroSignal explicitly aligns latent states to stable canonical identities before
signals use them.

### Asset lifecycle
ETF proxies are only tradable after inception.

The backtest cannot use an instrument before its availability date.

### Return contract
Price return, total return, adjusted price, execution price, and cash return are
explicit instead of implicit.

### Signal decay
A macro surprise does not remain equally relevant forever.

Surprise signals have configurable decay / persistence policies.

## Demo Asset Universe

A configurable demo may include:
- SPY
- QQQ
- SHY
- TLT
- TIP
- GLD
- UUP
- USO

These are research defaults, not investment recommendations.

## Regime Models

- rule-based macro quadrants,
- Gaussian Mixture Model,
- Hidden Markov Model,
- PCA / dynamic-factor macro state.

## Portfolio Baselines

- equal weight,
- static diversified allocation,
- long/flat score,
- volatility targeting,
- risk parity,
- constrained mean-variance research baseline.

## Mandatory Backtest Gate

Before every decision:

```text
max(required_input.available_at) <= decision_timestamp
```

If false:

```text
BLOCK RUN
```

## Deliverables

The final repository should produce:
- PIT macro panel,
- release calendar,
- data-freshness matrix,
- consensus / forecast table,
- surprise / forecast-error table,
- macro factors,
- regime probabilities,
- state-alignment diagnostics,
- event studies,
- signal table,
- portfolio weights,
- walk-forward backtest,
- gross/net performance,
- selection-bias disclosure,
- research report,
- Streamlit dashboard,
- historical decision audit trail.

## Development Setup

Requires Python 3.11+.

```bash
python -m venv .venv
# Windows: .venv\Scriptsctivate    POSIX: source .venv/bin/activate
python -m pip install -e ".[dev]"

macrosignal version
pytest
ruff check .
python scripts/validate_project.py
```

### Repository Health Check

`python scripts/validate_project.py` (or `macrosignal validate`) runs
`macrosignal.validation`: required files, `pyproject.toml` parsing, unique task
ids with backward dependencies and a `docs/TASKS.md` ledger consistent with
`docs/PROJECT_PHASES_AND_TASKS.md`, internal Markdown links, unresolved
`configs/*.yaml` paths, research-config schema validation, tracked
secret-prone files (`.env`, keys, credentials), credential-looking content,
non-empty secrets in `.env.example`, and prior-project contamination. It exits
non-zero on any blocking issue. The structural checks need only the standard
library, so CI runs the script before installing dependencies (config-schema
validation is then reported as skipped) and again via `macrosignal validate`
after installation.

## Offline Demo (free-research mode)

The whole pipeline runs offline on a deterministic **synthetic** dataset (no API keys, no
downloads; results carry no economic meaning):

```bash
macrosignal demo          # data -> features -> regimes -> backtest -> report + dashboard bundle
macrosignal dashboard     # read-only Streamlit view of the completed run
```

or stage by stage:

```bash
macrosignal data build            # synthetic raw snapshot (or --source fred --series CPIAUCSL)
macrosignal features build        # weekly point-in-time ragged-edge feature frame
macrosignal regimes fit           # yearly walk-forward HMM refits, aligned, filtered
macrosignal backtest run          # ablation suite + backtest artifact
macrosignal report build          # research report + dashboard bundle
macrosignal validate              # repository integrity checks
```

`data build --source fred` fetches real FRED/ALFRED initial releases and needs
`MACROSIGNAL_FRED_API_KEY`; without it the command stops with a clear message. See
[docs/CLI.md](docs/CLI.md) and [docs/DASHBOARD.md](docs/DASHBOARD.md).

Before tagging a release follow [docs/RELEASE_CHECKLIST.md](docs/RELEASE_CHECKLIST.md) (secrets,
data licensing, assets, clean-clone demo, screenshots/results, tag instructions).

## License

The code is released under the [MIT License](LICENSE).  Data obtained from external sources keeps
its own terms; see [docs/DATA_LICENSE_POLICY.md](docs/DATA_LICENSE_POLICY.md).

## Configuration

Committed research configs live in `configs/research/*.yaml`. Each declares a
`kind` (`daily_research`, `walk_forward`, `event_study`) and references the
series registry, release map, assets, regimes and signals configs by paths
relative to the project root. `macrosignal.config.load_research_config` loads
them into typed, frozen pydantic models; unknown fields, invalid references and
policy violations (e.g. labelling model forecast error as market surprise, or
smoothed HMM probabilities for signals) fail with actionable errors.

```bash
macrosignal config validate configs/research/demo_daily.yaml
```

Secrets and machine-specific settings never go in committed configs. They are
read by `macrosignal.config.Settings` from `MACROSIGNAL_*` environment variables
or a local git-ignored `.env` (see `.env.example`).

## Claude Code Workflow

Every task:

```text
Implement
→ Test
→ PIT / Leakage Check
→ Update Docs
→ git diff --check
→ Commit
→ Push
→ Verify
→ STOP
```

Start with Task 1.1 in `docs/PROJECT_PHASES_AND_TASKS.md`.

## Final Design Audit

The frozen design decisions, intentional limitations, and implementation release
criteria are documented in `docs/FINAL_AUDIT.md`.
