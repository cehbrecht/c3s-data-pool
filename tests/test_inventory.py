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
