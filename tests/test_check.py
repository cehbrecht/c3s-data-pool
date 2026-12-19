import gzip
import hashlib

import pytest

from c3s_data_pool.check import select_sample
from c3s_data_pool.cli import main


@pytest.fixture
def pool(tmp_path):
    target = tmp_path / "pool"
    target.mkdir()
    catalog = tmp_path / "catalog.csv"
    rows = ["path,size,sha256"]
    for i in range(10):
        data = bytes([i])
        (target / f"{i}.nc").write_bytes(data)
        rows.append(f"{i}.nc,1,{hashlib.sha256(data).hexdigest()}")
    catalog.write_text("\n".join(rows) + "\n")
    return target, catalog, ["check", "--target", str(target), "--catalog", str(catalog)]


def test_check_reads_only_sample_and_continues_after_errors(pool, capsys):
    target, catalog, args = pool
    assert main(args + ["--sample-rate", "1"]) == 0
    selected = select_sample(catalog, "c3s-cmip6", 0.05, None)[1][0][0]
    others = [p for p in target.iterdir() if p.name != selected]
    others[0].write_bytes(b"x")
    others[1].unlink()
    others[2].write_bytes(b"xx")
    others[3].unlink()
    others[3].symlink_to(target / selected)
    assert main(args) == 0
    assert "selected=1 " in capsys.readouterr().err
    assert main(args + ["--sample-size", "10"]) == 1
    log = capsys.readouterr().err
    assert "sha256 mismatch" in log and "size mismatch" in log
    assert "expected regular file" in log and "passed=6 failed=4" in log


def test_check_reproducible_nested_samples(pool):
    _, catalog, _ = pool
    small = select_sample(catalog, "a", 0.3, None)[1]
    header, *rows = catalog.read_text().splitlines()
    catalog.write_text("\n".join([header, *reversed(rows)]))
    assert len(small) == 3
    assert small == select_sample(catalog, "a", 1, 5)[1][:3]
    assert small != select_sample(catalog, "b", 0.3, None)[1]


def test_check_config_and_dry_run(pool, tmp_path, write_config, capsys):
    _, catalog, _ = pool
    with gzip.open(tmp_path / "new.csv.gz", "wb") as stream:
        stream.write(catalog.read_bytes())
    config = tmp_path / "config.toml"
    write_config(
        config,
        {
            "collections": {
                "test": {"catalog": "old.csv", "target": "absent", "check_catalog": "new.csv.gz"}
            }
        },
    )
    args = ["check", "--config", str(config), "--collection", "test", "--dry-run"]
    assert main(args) == 0
    assert "planned_bytes=1" in capsys.readouterr().err
    assert main(args + ["--catalog", "absent.csv"]) == 1


@pytest.mark.parametrize("bad", ["", "xyz", "0" * 63, "0" * 65])
def test_bad_checksum_even_outside_sample(pool, bad):
    _, catalog, args = pool
    with catalog.open("a") as stream:
        stream.write(f"bad.nc,1,{bad}\n")
    assert main(args + ["--dry-run"]) == 1


@pytest.mark.parametrize("path", ["../outside", "/absolute", "0.nc"])
def test_check_rejects_unsafe_and_duplicate_paths(pool, path):
    _, catalog, args = pool
    with catalog.open("a") as stream:
        stream.write(f"{path},1,{'0' * 64}\n")
    assert main(args) == 1


@pytest.mark.parametrize(
    "option", [["--sample-rate", "0"], ["--sample-rate", "1.1"], ["--sample-size", "-1"]]
)
def test_invalid_sample(pool, option):
    assert main(pool[2] + option) == 2


def test_default_sample_is_five_percent_rounded_up(pool, capsys):
    _, catalog, args = pool
    with catalog.open("a") as stream:
        for i in range(10, 101):
            stream.write(f"{i}.nc,1,{'0' * 64}\n")
    assert main(args + ["--dry-run"]) == 0
    assert "rows=101 selected=6 " in capsys.readouterr().err
