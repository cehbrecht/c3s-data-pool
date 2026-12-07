"""Cleanup operates only on explicit artifact names inside the selected subtree."""

import os
from pathlib import Path

import pytest

from c3s_data_pool.cli import main


@pytest.fixture
def artifacts(tmp_path):
    target = tmp_path / "ScenarioMIP"
    version = target / "model/v20260101"
    version.mkdir(parents=True)
    data = version / "data.nc"
    data.write_bytes(b"climate data")
    (version.parent / "latest").symlink_to(version, target_is_directory=True)
    latest = target / "other/latest"
    latest.mkdir(parents=True)
    (latest / "duplicate.nc").write_bytes(b"duplicate")
    (target / "inventory.paths.txt").write_text("paths")
    (target / "latests").mkdir()
    (target / "keep.paths.txt.bak").write_text("keep")
    return target, data


def test_default_dry_run(artifacts, capsys):
    target, data = artifacts
    assert main(["clean", "--target", str(target)]) == 0
    assert (target / "model/latest").is_symlink()
    assert (target / "other/latest/duplicate.nc").is_file()
    assert (target / "inventory.paths.txt").is_file()
    assert data.read_bytes() == b"climate data"
    assert "matched=3 removed=0 errors=0" in capsys.readouterr().err


def test_apply_and_repeat_preserve_data(artifacts):
    target, data = artifacts
    before = data.stat()
    for _ in range(2):
        assert main(["clean", "--target", str(target), "--apply", "--batch"]) == 0
    assert not (target / "model/latest").exists()
    assert not (target / "other/latest").exists()
    assert not (target / "inventory.paths.txt").exists()
    assert (target / "latests").is_dir()
    assert (target / "keep.paths.txt.bak").read_text() == "keep"
    assert data.read_bytes() == b"climate data"
    assert data.stat().st_ino == before.st_ino


def test_no_symlink_traversal(tmp_path):
    target = tmp_path / "pool"
    target.mkdir()
    external = tmp_path / "external"
    external.mkdir()
    keep = external / "keep.paths.txt"
    keep.write_text("keep")
    (target / "other").symlink_to(external, target_is_directory=True)
    (target / "latest").symlink_to(external, target_is_directory=True)
    (target / "broken.paths.txt").symlink_to(external / "missing")
    assert main(["clean", "--target", str(target), "--apply", "--batch"]) == 0
    assert keep.read_text() == "keep"
    assert (target / "other").is_symlink()
    assert not (target / "latest").is_symlink()
    assert not (target / "broken.paths.txt").is_symlink()


@pytest.mark.parametrize("answer", ["n", "", "yes"])
def test_confirmation(artifacts, monkeypatch, answer):
    target, _ = artifacts
    monkeypatch.setattr("builtins.input", lambda: answer)
    assert main(["clean", "--target", str(target), "--apply"]) == (0 if answer == "yes" else 1)
    assert (target / "inventory.paths.txt").exists() == (answer != "yes")


def test_batch_alone_is_dry_run(artifacts):
    target, _ = artifacts
    assert main(["clean", "--target", str(target), "--batch"]) == 0
    assert (target / "inventory.paths.txt").exists()


def test_refuse_linked_root_and_ancestor(artifacts, tmp_path):
    target, _ = artifacts
    alias = tmp_path / "alias"
    alias.symlink_to(target, target_is_directory=True)
    for path in (alias, alias / "model"):
        assert main(["clean", "--target", str(path), "--apply", "--batch"]) == 2
    assert (target / "inventory.paths.txt").exists()


@pytest.mark.parametrize("target", ["/", "missing", "ScenarioMIP/../ScenarioMIP"])
def test_invalid_root(artifacts, tmp_path, monkeypatch, target):
    monkeypatch.chdir(tmp_path)
    assert main(["clean", "--target", target, "--apply", "--batch"]) == 2


def test_log_must_be_outside_target(artifacts):
    target, _ = artifacts
    log = target / "clean.log"
    assert main(["clean", "--target", str(target), "--log-file", str(log)]) == 2
    assert not log.exists()


def test_deletion_error_continues(artifacts, monkeypatch, tmp_path):
    target, data = artifacts
    real_unlink = os.unlink

    def fail_manifest(path, *args, **kwargs):
        if Path(path).name == "inventory.paths.txt":
            raise PermissionError("test denied")
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", fail_manifest)
    log = tmp_path / "clean.log"
    assert (
        main(["clean", "--target", str(target), "--apply", "--batch", "--log-file", str(log)]) == 1
    )
    assert "ERROR clean failed" in log.read_text()
    assert "removed=2 errors=1" in log.read_text()
    assert data.is_file()


def test_read_only_dry_run_uses_no_write_operations(artifacts, monkeypatch):
    target, _ = artifacts

    def unexpected(*args, **kwargs):
        raise AssertionError("dry-run attempted data mutation")

    monkeypatch.setattr(os, "unlink", unexpected)
    monkeypatch.setattr("shutil.rmtree", unexpected)
    assert main(["clean", "--target", str(target), "--dry-run"]) == 0


def test_config_target_relative_and_subdir(artifacts, tmp_path):
    target, data = artifacts
    config = tmp_path / "clean.toml"
    config.write_text(
        '[clean]\ndirectory_names = ["latests"]\nfile_suffixes = []\n'
        '[collections.demo]\ntarget = "."\n'
    )
    args = ["clean", "--config", str(config), "--collection", "demo", "--subdir", "ScenarioMIP"]
    assert main(args) == 0
    assert (target / "latests").exists()
    assert main([*args, "--apply", "--batch"]) == 0
    assert not (target / "latests").exists()
    assert (target / "model/latest").is_symlink()
    assert (target / "inventory.paths.txt").exists()
    assert data.is_file()


def test_collection_rules_override_global(artifacts, tmp_path):
    target, _ = artifacts
    config = tmp_path / "clean.toml"
    config.write_text(
        '[clean]\ndirectory_names = ["latests"]\nfile_suffixes = [".bak"]\n'
        '[collections.demo]\ntarget = "ScenarioMIP"\n'
        '[collections.demo.clean]\ndirectory_names = ["latest"]\n'
    )
    assert (
        main(["clean", "--config", str(config), "--collection", "demo", "--apply", "--batch"]) == 0
    )
    assert (target / "latests").exists()
    assert not (target / "model/latest").is_symlink()
    assert not (target / "keep.paths.txt.bak").exists()
    assert (target / "inventory.paths.txt").is_file()


def test_explicit_target_with_global_rules(artifacts, tmp_path):
    target, _ = artifacts
    config = tmp_path / "clean.toml"
    config.write_text('[clean]\ndirectory_names = []\nfile_suffixes = [".bak"]\n')
    assert (
        main(["clean", "--config", str(config), "--target", str(target), "--apply", "--batch"]) == 0
    )
    assert not (target / "keep.paths.txt.bak").exists()
    assert (target / "inventory.paths.txt").exists()
    assert (target / "other/latest").exists()


@pytest.mark.parametrize(
    "settings",
    [
        'directory_names = ["../latest"]',
        'directory_names = ["*"]',
        'directory_names = ["."]',
        'directory_names = "latest"',
        "directory_names = [123]",
        'file_suffixes = [""]',
        'file_suffixes = ["*.paths.txt"]',
        'file_suffixes = ["paths.txt"]',
        'file_suffixes = [".nc/other"]',
        'file_sufixes = [".nc"]',
    ],
)
def test_invalid_rules_make_no_changes(artifacts, tmp_path, settings):
    target, _ = artifacts
    config = tmp_path / "clean.toml"
    config.write_text(f"[clean]\n{settings}\n")
    assert (
        main(["clean", "--config", str(config), "--target", str(target), "--apply", "--batch"]) == 2
    )
    assert (target / "inventory.paths.txt").exists()


@pytest.mark.parametrize("subdir", ["../outside", "/absolute", "a//b", "a/./b"])
def test_invalid_config_subdir(artifacts, subdir):
    target, _ = artifacts
    assert main(["clean", "--target", str(target), "--subdir", subdir, "--apply", "--batch"]) == 2
    assert (target / "inventory.paths.txt").exists()


def test_clean_requires_explicit_scope(tmp_path):
    config = tmp_path / "clean.toml"
    config.write_text('[clean]\ndirectory_names = ["latest"]\n')
    assert main(["clean", "--config", str(config)]) == 2
    assert main(["clean", "--collection", "demo"]) == 2
    assert main(["clean", "--config", str(config), "--collection", "missing"]) == 2
    assert main(["clean"]) == 2
