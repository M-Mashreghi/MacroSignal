# Asset Licence Register

Every tracked binary or media asset (images, fonts, PDFs, spreadsheets, binary data files) must be
listed here with its source and licence; `macrosignal validate` fails on any unlisted asset
(`check_release_hygiene`).

| path | source | licence |
|---|---|---|
| `docs/images/dashboard_audit.png` | own capture of the dashboard on the synthetic demo (2026-12-08) | MIT (project licence) |
| `docs/images/dashboard_macro.png` | own capture of the dashboard on the synthetic demo (2026-12-08) | MIT (project licence) |
| `docs/images/dashboard_portfolio.png` | own capture of the dashboard on the synthetic demo (2026-12-08) | MIT (project licence) |
| `docs/images/dashboard_regimes.png` | own capture of the dashboard on the synthetic demo (2026-12-08) | MIT (project licence) |

The repository ships no third-party binary or media assets; the only images are the project's
own dashboard screenshots listed above.  Figures produced by the
research report builder are generated SVG files under `reports/` (git-ignored) and are not tracked.
README screenshots, when added, are the project's own captures of the dashboard running on the
synthetic demo and must be listed above with their path in backticks before they are committed.
