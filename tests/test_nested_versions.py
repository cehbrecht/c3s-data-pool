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
                "repair",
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
    assert main(["repair", "--target", str(root)]) == 0
    report = capsys.readouterr().err
    assert "candidates=2 empty=0 non_empty=2 unknown=0 indexed_non_empty=2 live_checks=0" in report


def test_stale_index_and_symlink_are_unknown(tmp_path, index, capsys):
    rows, _ = index
    root = tmp_path / "pool"
    root.mkdir()
    (tmp_path / "outside" / PAIR).mkdir(parents=True)
    (root / "alias").symlink_to(tmp_path / "outside")
    rows.extend([(root / "alias" / PAIR, DIR), (root / "gone" / PAIR, DIR)])
    assert main(["repair", "--target", str(root)]) == 1
    assert "candidates=2 empty=0 non_empty=0 unknown=2" in capsys.readouterr().err


def test_empty_index_and_invalid_scope(tmp_path, index, capsys):
    rows, calls = index
    args = ["repair", "--target", str(tmp_path / "pool")]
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
    assert main(["repair", "--target", str(tmp_path / "pool")]) == 1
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
    assert main(["repair", "--target", str(root), "--check-outer"]) == 0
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
    assert main(["repair", "--target", str(root), "--check-outer"]) == 1
    report = capsys.readouterr().err
    assert (
        "outer-versions summary: candidates=3 only_duplicate=0 other_entries=0 unknown=3" in report
    )


def test_review_plan_shared_ancestors_and_blockers(tmp_path, index, capsys):
    rows, calls = index
    root = tmp_path / "pool"
    table = root / "ScenarioMIP/model/experiment/member/Amon"
    first = table / "hurs/gn" / PAIR
    second = table / "hurs/gn/v20200101/v20200101"
    third = table / "hurs/gr" / PAIR
    other_version = table / "tas/gn" / PAIR
    other_grid = table / "pr/gn" / PAIR
    outer_sibling = table / "hus/gn" / PAIR
    full = table / "hur/gn" / PAIR
    for path in (first, second, third, other_version, other_grid, outer_sibling, full):
        path.mkdir(parents=True)
        rows.append((path, DIR))
    (other_version.parents[1] / "v20190101").mkdir()
    (other_grid.parents[2] / "gr").symlink_to("missing")
    (outer_sibling.parent / ".hidden").touch()
    (full / "data.nc").touch()
    rows.append((first, DIR))
    before = set(root.rglob("*"))
    plan = tmp_path / "review.csv"
    assert main(["repair", "--target", str(root), "--plan", str(plan)]) == 0
    assert len(calls) == 1
    assert set(root.rglob("*")) == before
    report = capsys.readouterr().err
    assert "grid summary: checked=4 only_affected=3 other_entries=1 unknown=0" in report
    assert "variable summary: checked=2 only_affected=1 other_entries=1 unknown=0" in report
    assert "review summary: inner=6 outer=5 grid=3 variable=1 total=15" in report
    with plan.open() as stream:
        records = list(csv.DictReader(stream))
    paths = [Path(row["path"]) for row in records]
    assert len(set(paths)) == len(paths) == 15
    assert paths[-1] == table / "hurs"
    assert all(row["condition"] == "empty" for row in records[:6])
    assert all(row["condition"] == "after_children" for row in records[6:])
    assert table not in paths and full not in paths and outer_sibling.parent not in paths
    assert other_version.parents[1] not in paths and other_grid.parents[2] not in paths
    for i, path in enumerate(paths):
        if path.parent in paths:
            assert i < paths.index(path.parent)


def test_ancestor_scope_and_plan_protection(tmp_path, index, capsys):
    rows, calls = index
    root = tmp_path / "pool"
    inner = root / "tas/gn" / PAIR
    inner.mkdir(parents=True)
    rows.append((inner, DIR))
    args = ["repair", "--target", str(root), "--subdir", "tas/gn"]
    assert main([*args, "--check-ancestors"]) == 0
    assert "review summary: inner=1 outer=1 grid=0 variable=0 total=2" in capsys.readouterr().err
    existing = tmp_path / "existing.csv"
    existing.write_text("keep")
    for filename in (existing, root / "plan.csv"):
        assert main([*args, "--plan", str(filename)]) == 2
    assert existing.read_text() == "keep"
    assert len(calls) == 1
    rows.append((inner.parents[1] / "v20210101/v20210101", DIR))
    plan = tmp_path / "incomplete.csv"
    assert main([*args, "--plan", str(plan)]) == 1
    assert not plan.exists()


@pytest.mark.parametrize("command", ["repair", "nested-versions"])
def test_repair_alias_and_read_only_options(command, tmp_path, index, capsys):
    rows, _ = index
    root = tmp_path / "pool"
    inner = root / "Amon/tas/gn" / PAIR
    inner.mkdir(parents=True)
    rows.append((inner, DIR))
    args = [command, "--target", str(root), "--check-ancestors"]
    assert main(args) == 0
    report = capsys.readouterr().err
    assert "nested-versions summary: candidates=1 empty=1" in report
    assert "review summary: inner=1 outer=1 grid=1 variable=1 total=4" in report
    assert "Repair report completed. Log:" in report
    with pytest.raises(SystemExit) as exc:
        main([*args, "--apply"])
    assert exc.value.code == 2
    assert inner.is_dir()
