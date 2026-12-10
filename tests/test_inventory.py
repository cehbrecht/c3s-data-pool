"""Exercise the LimScaup wrapper using synthetic exports, without Lustre."""

import csv
import subprocess
from pathlib import Path

import pytest

from c3s_data_pool.cli import main

ROOT = "/work/ik1017/C3SCMIP6/data/c3s-cmip6"


@pytest.fixture
def fake_find(monkeypatch):
    calls = []
    rows = [
        [f"{ROOT}/ScenarioMIP/model/v20260101/file.nc", "12345", "33188", "2026-12-10 00:00:00"]
    ]
    state = {"rows": rows, "columns": ["path", "size", "mode", "last_db_update"], "code": 0}

    def run(command, **kwargs):
        calls.append(command)
        assert kwargs == {"capture_output": True, "text": True, "check": False}
        if state.get("exception"):
            raise state["exception"]
        destination = Path(command[command.index("--save") + 1])
        assert not destination.exists()
        with destination.open("w", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(state["columns"])
            writer.writerows(state["rows"])
        if state.get("race"):
            state["race"].write_text("other writer")
        return subprocess.CompletedProcess(command, state["code"], "index snapshot information", "")

    monkeypatch.setattr("c3s_data_pool.inventory.subprocess.run", run)
    return state, calls


def test_config_target_raw_csv_and_log(tmp_path, fake_find):
    state, calls = fake_find
    config = tmp_path / "config.toml"
    config.write_text(f'[collections.demo]\ntarget = "{ROOT}"\n')
    output = tmp_path / "inventory.csv"
    log = tmp_path / "inventory.log"
    assert (
        main(
            [
                "inventory",
                "--config",
                str(config),
                "--collection",
                "demo",
                "--subdir",
                "ScenarioMIP",
                "--output",
                str(output),
                "--log-file",
                str(log),
            ]
        )
        == 0
    )
    assert calls[0][:7] == [
        "limscaup-find",
        f"{ROOT}/ScenarioMIP/*.nc",
        "--add",
        "size",
        "--add",
        "mode",
        "--filter",
    ]
    with output.open() as stream:
        reader = csv.reader(stream)
        assert next(reader) == state["columns"]
        assert list(reader) == state["rows"]
    assert "last_db_update=2026-12-10 00:00:00" in log.read_text()
    assert "not verified exact byte counts" in log.read_text()
    assert "files=1 indexed_bytes=12345" in log.read_text()
    assert not list(tmp_path.glob(".c3s-inventory-*"))


def test_explicit_target_without_data_mount(tmp_path, fake_find):
    output = tmp_path / "inventory.csv"
    # ROOT does not exist on the development machine: no stat/traversal is needed.
    assert main(["inventory", "--target", ROOT, "--output", str(output), "--batch"]) == 0


@pytest.mark.parametrize("kind", ["file", "symlink"])
def test_refuse_existing_output(tmp_path, fake_find, kind):
    _, calls = fake_find
    output = tmp_path / "inventory.csv"
    if kind == "file":
        output.write_text("original")
    else:
        output.symlink_to(tmp_path / "missing")
    assert main(["inventory", "--target", ROOT, "--output", str(output)]) == 2
    assert calls == []
    if kind == "file":
        assert output.read_text() == "original"
    else:
        assert output.is_symlink()


@pytest.mark.parametrize("failure", ["exit", "missing", "interrupt", "race"])
def test_failed_export_never_publishes_partial_csv(tmp_path, fake_find, failure):
    state, _ = fake_find
    output = tmp_path / "inventory.csv"
    if failure == "exit":
        state["code"] = 3
    elif failure == "missing":
        state["exception"] = FileNotFoundError("limscaup-find")
    elif failure == "interrupt":
        state["exception"] = KeyboardInterrupt()
    else:
        state["race"] = output
    assert main(["inventory", "--target", ROOT, "--output", str(output)]) == (
        130 if failure == "interrupt" else 1
    )
    if failure == "race":
        assert output.read_text() == "other writer"
    else:
        assert not output.exists()
    assert not list(tmp_path.glob(".c3s-inventory-*"))


@pytest.mark.parametrize(
    "path,size,mode",
    [
        ("/other/file.nc", "12", "33188"),
        (f"{ROOT}/../file.nc", "12", "33188"),
        (f"{ROOT}/latest/file.nc", "12", "33188"),
        (f"{ROOT}/file.txt", "12", "33188"),
        (f"{ROOT}/file.nc", "-1", "33188"),
        (f"{ROOT}/file.nc", "4096.0", "33188"),
        (f"{ROOT}/file.nc", "12", "41471"),
        (f"{ROOT}/file.nc", "12", "invalid"),
    ],
)
def test_invalid_export_rejected(tmp_path, fake_find, path, size, mode):
    state, _ = fake_find
    state["rows"] = [[path, size, mode, "date"]]
    output = tmp_path / "inventory.csv"
    assert main(["inventory", "--target", ROOT, "--output", str(output)]) == 1
    assert not output.exists()


def test_empty_inventory_allowed_with_warning(tmp_path, fake_find, capsys):
    state, _ = fake_find
    state["rows"] = []
    output = tmp_path / "inventory.csv"
    assert main(["inventory", "--target", ROOT, "--output", str(output)]) == 0
    assert "inventory is empty" in capsys.readouterr().err


def test_zero_size_is_preserved_and_reported(tmp_path, fake_find, capsys):
    state, _ = fake_find
    state["rows"][0][1] = "0"
    assert main(["inventory", "--target", ROOT, "--output", str(tmp_path / "inventory.csv")]) == 0
    assert "zero_sizes=1" in capsys.readouterr().err


@pytest.mark.parametrize(
    "options",
    [
        [],
        ["--config", "missing.toml"],
        ["--collection", "demo"],
        ["--target", "/"],
        ["--target", "/work/*"],
        ["--target", ROOT, "--subdir", "../outside"],
    ],
)
def test_invalid_scope(tmp_path, fake_find, options):
    _, calls = fake_find
    assert main(["inventory", *options, "--output", str(tmp_path / "inventory.csv")]) == 2
    assert not calls


def test_protect_output_from_log(tmp_path, fake_find):
    _, calls = fake_find
    output = tmp_path / "inventory.csv"
    assert (
        main(["inventory", "--target", ROOT, "--output", str(output), "--log-file", str(output)])
        == 2
    )
    assert not output.exists()
    assert not calls


def test_bad_header(tmp_path, fake_find):
    state, _ = fake_find
    state["columns"] = ["wrong", "size", "mode", "last_db_update"]
    output = tmp_path / "inventory.csv"
    assert main(["inventory", "--target", ROOT, "--output", str(output)]) == 1
    assert not output.exists()


def write_sample_inventory(tmp_path, count=30):
    inventory = tmp_path / "sample.csv"
    paths = []
    with inventory.open("w", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["path", "size", "mode", "last_db_update"])
        for index in range(count):
            path = tmp_path / f"file-{index}.nc"
            path.write_bytes(b"data")
            paths.append(path)
            writer.writerow([str(path), 4, 33188, "2026-12-09 00:00:00"])
    return inventory, paths


def test_verify_default_stats_only_ten_files(tmp_path, fake_find, monkeypatch, capsys):
    inventory, paths = write_sample_inventory(tmp_path)
    _, calls = fake_find
    original = Path.stat
    checked = []

    def tracked(path, *args, **kwargs):
        if path in paths:
            checked.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", tracked)
    before = inventory.read_bytes()
    assert main(["inventory", "--verify", str(inventory)]) == 0
    assert len(checked) == 10
    assert len(set(checked)) == 10
    assert not calls
    assert inventory.read_bytes() == before
    output = capsys.readouterr().err
    assert "sample check only" in output
    assert "inventory_rows=30 checked=10 matched=10 failures=0" in output


def test_verify_custom_sample_reproducible(tmp_path):
    inventory, _ = write_sample_inventory(tmp_path)
    results = []
    for index in range(2):
        log = tmp_path / f"sample-{index}.log"
        assert (
            main(
                [
                    "inventory",
                    "--verify",
                    str(inventory),
                    "--sample-size",
                    "5",
                    "--log-file",
                    str(log),
                ]
            )
            == 0
        )
        results.append(
            [
                line.split("sample OK", 1)[1]
                for line in log.read_text().splitlines()
                if "sample OK" in line
            ]
        )
    assert results[0] == results[1]
    assert len(results[0]) == 5


def test_verify_reports_mismatch_missing_and_type_and_continues(tmp_path, capsys):
    inventory, paths = write_sample_inventory(tmp_path, count=4)
    paths[0].write_bytes(b"changed size")
    paths[1].unlink()
    paths[2].unlink()
    paths[2].mkdir()
    assert main(["inventory", "--verify", str(inventory)]) == 1
    output = capsys.readouterr().err
    assert "size mismatch: indexed=4 actual=12" in output
    assert "not a regular file" in output
    assert "checked=4 matched=1 failures=3" in output


def test_verify_optional_target_enforces_scope_before_stat(tmp_path, fake_find, capsys):
    inventory, _ = write_sample_inventory(tmp_path)
    assert main(["inventory", "--verify", str(inventory), "--target", ROOT]) == 1
    assert "path outside target" in capsys.readouterr().err
    assert not fake_find[1]


def test_verify_empty_is_incomplete(tmp_path, capsys):
    inventory, _ = write_sample_inventory(tmp_path, count=0)
    assert main(["inventory", "--verify", str(inventory)]) == 1
    assert "cannot verify an empty inventory" in capsys.readouterr().err


def test_verify_log_cannot_modify_inventory(tmp_path):
    inventory, _ = write_sample_inventory(tmp_path)
    original = inventory.read_bytes()
    assert main(["inventory", "--verify", str(inventory), "--log-file", str(inventory)]) == 2
    assert inventory.read_bytes() == original


def test_sample_size_requires_verify(tmp_path, fake_find):
    assert (
        main(
            [
                "inventory",
                "--target",
                ROOT,
                "--output",
                str(tmp_path / "inventory.csv"),
                "--sample-size",
                "5",
            ]
        )
        == 2
    )
    assert not fake_find[1]


@pytest.mark.parametrize("value", ["0", "-1", "abc"])
def test_invalid_sample_size(tmp_path, value):
    with pytest.raises(SystemExit) as exc:
        main(["inventory", "--verify", str(tmp_path / "sample.csv"), "--sample-size", value])
    assert exc.value.code == 2
