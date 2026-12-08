"""Task 8.11: release hygiene checks (secrets, raw data, consensus history, assets, licence)."""

from __future__ import annotations

import subprocess
from pathlib import Path

from macrosignal.validation import (
    CONSENSUS_COLUMNS,
    MAX_FIXTURE_CONSENSUS_ROWS,
    check_release_hygiene,
    check_secrets,
)

HEADER = ",".join(sorted(CONSENSUS_COLUMNS))


def _git(root: Path, *files: str) -> None:
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "-f", *files], cwd=root, check=True)


def _write(root: Path, rel: str, text: str | bytes) -> str:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        p.write_bytes(text)
    else:
        p.write_text(text, encoding="utf-8")
    return rel


def _messages(root: Path) -> list[str]:
    return [f"{i.severity}:{i.message}" for i in check_release_hygiene(root)]


def test_clean_repo_only_warns_about_licence(tmp_path: Path) -> None:
    files = [
        _write(tmp_path, "README.md", "x"),
        _write(tmp_path, "data/raw/.gitkeep", ""),
        _write(tmp_path, "examples/consensus_template.csv", HEADER + "\n" + "a," * 6 + "a\n"),
    ]
    _git(tmp_path, *files)
    msgs = _messages(tmp_path)
    assert msgs == [
        "warning:no LICENSE file: the owner must choose a licence before a public release"
    ]
    _write(tmp_path, "LICENSE", "chosen by the owner")
    assert _messages(tmp_path) == []


def test_tracked_generated_data_is_blocked(tmp_path: Path) -> None:
    files = [
        _write(tmp_path, "LICENSE", "x"),
        _write(tmp_path, "data/raw/fred/obs.json", "{}"),
        _write(tmp_path, "reports/runs/r/report.md", "x"),
    ]
    _git(tmp_path, *files)
    msgs = _messages(tmp_path)
    assert any("data/raw/fred/obs.json" in m for m in msgs)
    assert any("reports/runs/r/report.md" in m for m in msgs)


def test_consensus_history_and_assets(tmp_path: Path) -> None:
    rows = "\n".join(["x," * 6 + "x"] * (MAX_FIXTURE_CONSENSUS_ROWS + 1))
    files = [
        _write(tmp_path, "LICENSE", "x"),
        _write(tmp_path, "src/vendor_consensus.csv", HEADER + "\nx,x,x,x,x,x,x\n"),
        _write(tmp_path, "tests/fixtures/big_consensus.csv", HEADER + "\n" + rows + "\n"),
        _write(tmp_path, "docs/shot.png", b"\x89PNG\r\n"),
        _write(tmp_path, "docs/ok.png", b"\x89PNG\r\n"),
        _write(tmp_path, "docs/ASSET_LICENSES.md", "| `docs/ok.png` | own capture | project |\n"),
    ]
    _git(tmp_path, *files)
    msgs = _messages(tmp_path)
    assert any("outside examples/fixtures: src/vendor_consensus.csv" in m for m in msgs)
    assert any("big_consensus.csv" in m and "rows" in m for m in msgs)
    assert any("docs/shot.png" in m for m in msgs)
    assert not any("docs/ok.png" in m for m in msgs)


def test_large_file_and_secret_detection(tmp_path: Path) -> None:
    files = [
        _write(tmp_path, "LICENSE", "x"),
        _write(tmp_path, "blob.txt", "a" * (1_048_576 + 1)),
        # assembled at runtime so this test file itself holds no credential-like line
        _write(tmp_path, "config.toml", "FRED_" + "API_KEY" + ' = "' + "ab12" * 8 + '"\n'),
    ]
    _git(tmp_path, *files)
    assert any("larger than 1 MiB" in m for m in _messages(tmp_path))
    assert check_secrets(tmp_path)


def test_this_repository_passes() -> None:
    root = Path(__file__).resolve().parents[2]
    errors = [i for i in check_release_hygiene(root) if i.severity == "error"]
    assert errors == []
