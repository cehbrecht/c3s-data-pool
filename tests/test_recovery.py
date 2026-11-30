import csv
import io
import os
from pathlib import Path

import pytest

from c3s_data_pool import recovery
from c3s_data_pool.catalog import open_catalog

DATA = b"\x89HDF\r\n\x1a\nsynthetic data"


class Response(io.BytesIO):
    def __init__(self, content=DATA, length=None):
        super().__init__(content)
        self.headers = {"Content-Length": str(len(content) if length is None else length)}


@pytest.fixture
def pool(tmp_path):
    root = tmp_path / "pool"
    file = root / "model/v1/file.nc"
    file.parent.mkdir(parents=True)
    file.touch()
    record = {
        "path": Path("model/v1/file.nc"),
        "size": len(DATA),
        "url": "http://example.test/a.nc",
    }
    return root, file, record


def test_recovery_replaces_only_empty_link_and_is_restartable(pool, tmp_path, monkeypatch):
    root, file, record = pool
    old = tmp_path / "old-zero.nc"
    os.link(file, old)
    file.chmod(0o444)
    old_info = old.stat()
    monkeypatch.setattr(recovery, "urlopen", lambda *a, **k: Response())
    assert recovery.recover_file(root, record)
    assert file.read_bytes() == DATA
    assert old.stat().st_ino == old_info.st_ino
    assert old.stat().st_mode == old_info.st_mode
    assert old.stat().st_size == 0
    assert old.read_bytes() == b""
    assert not file.samefile(old)
    assert not list(file.parent.glob(".c3s-recovery-*.part"))

    def forbidden(*args, **kwargs):
        pytest.fail("a completed recovery must not download or overwrite again")

    monkeypatch.setattr(recovery, "urlopen", forbidden)
    inode = file.stat().st_ino
    assert not recovery.recover_file(root, record)
    assert file.stat().st_ino == inode


def test_missing_file_can_be_recovered(pool, monkeypatch):
    root, file, record = pool
    file.unlink()
    monkeypatch.setattr(recovery, "urlopen", lambda *a, **k: Response())
    assert recovery.recover_file(root, record)
    assert file.read_bytes() == DATA


@pytest.mark.parametrize("kind", ["nonempty", "bad-header", "symlink", "directory", "parent-link"])
def test_recovery_refuses_conflicting_targets(pool, tmp_path, monkeypatch, kind):
    root, file, record = pool
    if kind == "nonempty":
        file.write_bytes(b"existing content")
    elif kind == "bad-header":
        file.write_bytes(b"x" * len(DATA))
    elif kind == "symlink":
        file.unlink()
        file.symlink_to(tmp_path / "missing")
    elif kind == "directory":
        file.unlink()
        file.mkdir()
    else:
        file.parent.rename(tmp_path / "elsewhere")
        file.parent.symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    before = file.lstat()

    def forbidden(*args, **kwargs):
        pytest.fail("conflicting targets must be rejected before downloading")

    monkeypatch.setattr(recovery, "urlopen", forbidden)
    with pytest.raises(ValueError):
        recovery.recover_file(root, record)
    assert file.lstat() == before


@pytest.mark.parametrize("failure", ["short", "header", "length", "interrupted", "read-error"])
def test_failed_download_keeps_placeholder_and_cleans_up(pool, monkeypatch, failure):
    root, file, record = pool
    inode = file.stat().st_ino

    def response(*args, **kwargs):
        if failure == "interrupted":
            raise KeyboardInterrupt()
        if failure == "read-error":
            raise OSError("synthetic network failure")
        if failure == "header":
            return Response(b"x" * len(DATA))
        if failure == "length":
            return Response(length=1000)
        return Response(DATA[:-1], length=len(DATA))

    monkeypatch.setattr(recovery, "urlopen", response)
    with pytest.raises((ValueError, OSError, KeyboardInterrupt)):
        recovery.recover_file(root, record)
    assert file.stat().st_size == 0
    assert file.stat().st_ino == inode
    assert not list(file.parent.glob(".c3s-recovery-*.part"))


def test_changed_destination_is_never_replaced(pool, monkeypatch):
    root, file, record = pool

    def response(*args, **kwargs):
        file.write_bytes(b"concurrent content")
        return Response()

    monkeypatch.setattr(recovery, "urlopen", response)
    with pytest.raises(ValueError, match="destination changed"):
        recovery.recover_file(root, record)
    assert file.read_bytes() == b"concurrent content"
    assert not list(file.parent.glob(".c3s-recovery-*.part"))


def test_catalog_patch_preserves_metadata_and_input(tmp_path, pool):
    _, _, record = pool
    catalog = tmp_path / "input.csv"
    catalog.write_text(
        "path,size,mip_era,extra\nmodel/v1/file.nc,0,CORDEX,keep\nother.nc,12,CORDEX,other\n"
    )
    output = tmp_path / "v3.csv.gz"
    before = catalog.read_bytes()
    recovery.patched_catalog(catalog, output, [record])
    with open_catalog(output) as stream:
        rows = list(csv.DictReader(stream))
    assert rows == [
        {"path": "model/v1/file.nc", "size": str(len(DATA)), "mip_era": "CORDEX", "extra": "keep"},
        {"path": "other.nc", "size": "12", "mip_era": "CORDEX", "extra": "other"},
    ]
    assert catalog.read_bytes() == before
    assert not list(tmp_path.glob(".c3s-catalog-*.part"))
    before = output.read_bytes()
    with pytest.raises(FileExistsError):
        recovery.patched_catalog(catalog, output, [record])
    assert output.read_bytes() == before


def test_catalog_patch_rejects_missing_paths(tmp_path, pool):
    catalog = tmp_path / "input.csv"
    catalog.write_text("path,size,mip_era\nother.nc,0,CORDEX\n")
    output = tmp_path / "v3.csv.gz"
    with pytest.raises(ValueError, match="absent from catalog"):
        recovery.patched_catalog(catalog, output, [pool[2]])
    assert not output.exists()
    assert not list(tmp_path.glob(".c3s-catalog-*.part"))


def test_recovery_cli_dry_run_and_apply(pool, tmp_path, monkeypatch):
    root, file, record = pool
    manifest = tmp_path / "manifest.csv"
    manifest.write_text(f"path,size,url\n{record['path']},{record['size']},{record['url']}\n")
    catalog = tmp_path / "input.csv"
    catalog.write_text(f"path,size,mip_era\n{record['path']},0,CORDEX\n")
    output = tmp_path / "v3.csv.gz"
    args = [
        "--manifest",
        str(manifest),
        "--target",
        str(root),
        "--catalog",
        str(catalog),
        "--output-catalog",
        str(output),
        "--log-file",
        str(tmp_path / "recovery.log"),
    ]

    def forbidden(*args, **kwargs):
        pytest.fail("dry-run must not download")

    monkeypatch.setattr(recovery, "urlopen", forbidden)
    assert recovery.main(args) == 0
    assert file.stat().st_size == 0
    assert not output.exists()
    monkeypatch.setattr(recovery, "urlopen", lambda *a, **k: Response())
    assert recovery.main([*args, "--apply"]) == 0
    assert output.exists()
    assert file.read_bytes() == DATA


def test_checked_in_recovery_manifest():
    path = Path(__file__).parents[1] / "config/c3s-cordex_v20260107_v2_recovery.csv"
    records = recovery.read_manifest(path)
    assert len(records) == 4
    assert sum(record["size"] for record in records) == 3978051630
    assert all(record["url"].endswith(str(record["path"])) for record in records)


def test_recovery_continues_after_failure_without_publishing_catalog(pool, tmp_path, monkeypatch):
    root, file, record = pool
    other = root / "model/v1/other.nc"
    other.touch()
    manifest = tmp_path / "manifest.csv"
    manifest.write_text(
        f"path,size,url\n{record['path']},{len(DATA)},http://example.test/bad\n"
        f"model/v1/other.nc,{len(DATA)},http://example.test/good\n"
    )

    def download(url, **kwargs):
        if url.endswith("bad"):
            raise OSError("synthetic failure")
        return Response()

    monkeypatch.setattr(recovery, "urlopen", download)
    log = tmp_path / "run.log"
    output = tmp_path / "v3.csv.gz"
    assert (
        recovery.main(
            [
                "--manifest",
                str(manifest),
                "--target",
                str(root),
                "--catalog",
                "unused.csv",
                "--output-catalog",
                str(output),
                "--apply",
                "--log-file",
                str(log),
            ]
        )
        == 1
    )
    assert file.stat().st_size == 0
    assert other.read_bytes() == DATA
    assert not output.exists()
    assert "ERROR recovery failed" in log.read_text()
    assert "entries=2 failures=1" in log.read_text()
