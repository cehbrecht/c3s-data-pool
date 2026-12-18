"""Read-only nested version reports with a simulated LimScaup snapshot."""

import csv
import subprocess
from pathlib import Path

import pytest

from c3s_data_pool.cli import main

PAIR = "v20191122/v20191122"
DIR = 0o40755
FILE = 0o100644


@pytest.fixture
def index(monkeypatch):
    rows = []
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        with Path(command[command.index("--save") + 1]).open("w", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(["path", "mode", "last_db_update"])
            for path, mode in rows:
                writer.writerow([path, mode, "2026-12-17"])
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(subprocess, "run", run)
    return rows, calls


def test_mixed_report(tmp_path, index, capsys):
    rows, calls = index
    config = tmp_path / "pool.toml"
    config.write_text('[collections.demo]\ntarget="pool"\n')
    root = tmp_path / "pool/ScenarioMIP"
    empty, hidden, subdir, link, indexed = [root / name / PAIR for name in "abcde"]
    for path in (empty, hidden, subdir, link):
        path.mkdir(parents=True)
        rows.append((path, DIR))
    (hidden / ".partial").write_text("keep")
    (subdir / "child").mkdir()
    (link / "broken").symlink_to("missing")
    # The indexed positive is deliberately absent locally. It needs no live check.
    rows.extend([(indexed / "notes", FILE), (indexed, DIR), (empty, DIR)])
    rows.extend(
        [
            (root / "v20191122/v20191123", DIR),
            (root / "v1/v1", DIR),
            (root / "file" / PAIR, FILE),
            (root / "symlink" / PAIR, 0o120777),
            (root / "latest" / PAIR, DIR),
        ]
    )
    assert (
        main(
            [
                "nested-versions",
                "--config",
                str(config),
                "--collection",
                "demo",
                "--subdir",
                "ScenarioMIP",
            ]
        )
        == 0
    )
    assert len(calls) == 1
    assert calls[0][:5] == ["limscaup-find", f"{root}/*", "--add", "mode", "--filter"]
    report = capsys.readouterr().err
    assert "last_db_update=2026-12-17" in report
    assert f"empty (live) {empty}" in report
    assert f"non-empty (index) {indexed}" in report
    assert "candidates=5 empty=1 non_empty=4 unknown=0 indexed_non_empty=1 live_checks=4" in report
    assert (hidden / ".partial").read_text() == "keep"
    assert empty.is_dir()


def test_indexed_children_only_and_overlapping_pairs(tmp_path, index, capsys):
    rows, _ = index
    root = tmp_path / "pool"
    pair = root / PAIR
    third = pair / "v20191122"
    rows.extend([(third, DIR), (third / "latest", 0o120777), (pair, DIR)])
    assert main(["nested-versions", "--target", str(root)]) == 0
    report = capsys.readouterr().err
    assert "candidates=2 empty=0 non_empty=2 unknown=0 indexed_non_empty=2 live_checks=0" in report


def test_stale_index_and_symlink_are_unknown(tmp_path, index, capsys):
    rows, _ = index
    root = tmp_path / "pool"
    root.mkdir()
    (tmp_path / "outside" / PAIR).mkdir(parents=True)
    (root / "alias").symlink_to(tmp_path / "outside")
    rows.extend([(root / "alias" / PAIR, DIR), (root / "gone" / PAIR, DIR)])
    assert main(["nested-versions", "--target", str(root)]) == 1
    assert "candidates=2 empty=0 non_empty=0 unknown=2" in capsys.readouterr().err


def test_empty_index_and_invalid_scope(tmp_path, index, capsys):
    rows, calls = index
    args = ["nested-versions", "--target", str(tmp_path / "pool")]
    assert main(args) == 0
    assert "candidates=0" in capsys.readouterr().err
    rows.append((tmp_path / PAIR, DIR))
    assert main(args) == 1
    assert "summary" not in capsys.readouterr().err
    assert main([*args, "--subdir", "*"]) == 2
    assert main([*args, "--log-file", str(tmp_path / "pool/log")]) == 2
    with pytest.raises(SystemExit):
        main([*args, "--apply"])
    assert len(calls) == 2


def test_query_failure_no_fallback(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(
        subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 3, "", "offline")
    )
    assert main(["nested-versions", "--target", str(tmp_path / "pool")]) == 1
    report = capsys.readouterr().err
    assert "offline" in report and "summary" not in report


def test_check_outer(tmp_path, index, capsys):
    rows, calls = index
    root = tmp_path / "pool"
    only, data, hidden, subdir, link = [root / name / PAIR for name in "abcde"]
    for path in (only, data, hidden, subdir, link):
        path.mkdir(parents=True)
        rows.append((path, DIR))
    (data.parent / "data.nc").touch()
    (hidden.parent / ".partial").touch()
    (subdir.parent / "other").mkdir()
    (link.parent / "broken").symlink_to("missing")
    rows.extend([(only, DIR), (data / "indexed.nc", FILE)])
    assert main(["nested-versions", "--target", str(root), "--check-outer"]) == 0
    report = capsys.readouterr().err
    assert len(calls) == 1
    assert "candidates=5 empty=4 non_empty=1 unknown=0" in report
    assert (
        "outer-versions summary: candidates=5 only_duplicate=1 other_entries=4 unknown=0" in report
    )
    assert f"outer contains only duplicate (live) {only.parent}" in report
    assert "example='data.nc'" in report
    assert (data.parent / "data.nc").exists()


def test_outer_stale_or_replaced(tmp_path, index, capsys):
    rows, _ = index
    root = tmp_path / "pool"
    missing, replaced, gone = [root / name / PAIR for name in "abc"]
    missing.parent.mkdir(parents=True)
    replaced.parent.mkdir(parents=True)
    replaced.symlink_to(missing.parent)
    rows.extend([(missing, DIR), (replaced, DIR), (gone, DIR)])
    assert main(["nested-versions", "--target", str(root), "--check-outer"]) == 1
    report = capsys.readouterr().err
    assert (
        "outer-versions summary: candidates=3 only_duplicate=0 other_entries=0 unknown=3" in report
    )
