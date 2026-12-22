"""Exercise the Levante replacement workflow on a temporary pool."""

import hashlib
import os
import runpy
from pathlib import Path

import pytest

pytest.importorskip("netCDF4")


@pytest.fixture
def pool(tmp_path, monkeypatch):
    scripts = Path(__file__).resolve().parents[1] / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    api = runpy.run_path(str(scripts / "replace_giss.py"))
    root = tmp_path / "pool"
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    records = []
    paths = []
    for exp, var, period, *_ in api["FILES"]:
        path = root / api["relative_path"](exp, var, period)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"old")
        path.chmod(0o640)
        (tmp_path / path.name).hardlink_to(path)
        (downloads / path.name).write_bytes(b"new")
        hashes = [hashlib.sha256(data).hexdigest() for data in (b"new", b"old")]
        records.append((exp, var, period, 3, *hashes))
        paths.append(path)
    namespace = api["replace"].__globals__
    monkeypatch.setitem(namespace, "ROOT", root)
    monkeypatch.setitem(namespace, "FILES", records)
    return api["replace"], downloads, paths


def test_no_backups_preserves_hardlinks_and_allows_rerun(pool):
    replace, downloads, paths = pool
    replace(downloads)
    assert not list(downloads.glob("dkrz-backup-*"))
    assert all(p.read_bytes() == b"old" for p in paths)
    replace(downloads, True)
    replace(downloads, True)
    assert set(downloads.iterdir()) == {downloads / p.name for p in paths}
    for p in paths:
        assert p.read_bytes() == b"new"
        assert p.stat().st_mode & 0o777 == 0o640
        original = downloads.parent / p.name
        assert original.read_bytes() == b"old"
        assert not p.samefile(original)


@pytest.mark.parametrize("bad", ["download", "destination", "symlink"])
def test_preflight_aborts_before_first_replacement(pool, bad):
    replace, downloads, paths = pool
    last = paths[-1]
    if bad == "download":
        (downloads / last.name).write_bytes(b"bad")
    elif bad == "destination":
        last.write_bytes(b"bad")
    else:
        last.unlink()
        last.symlink_to(downloads / last.name)
    with pytest.raises(ValueError):
        replace(downloads, True)
    assert all(p.read_bytes() == b"old" for p in paths[:-1])
    assert not list(downloads.glob("dkrz-backup-*"))


def test_interrupted_replacement_is_resumable(pool, monkeypatch):
    replace, downloads, paths = pool
    rename = os.replace

    def interrupt(src, dst):
        if dst == paths[1]:
            raise OSError("interrupted")
        rename(src, dst)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", interrupt)
        with pytest.raises(OSError, match="interrupted"):
            replace(downloads, True)
    assert [p.read_bytes() for p in paths] == [b"new", b"old", b"old", b"old"]
    assert not list(downloads.parent.rglob("*.part"))
    assert not list(downloads.glob("dkrz-backup-*"))
    replace(downloads, True)
    assert all(p.read_bytes() == b"new" for p in paths)
