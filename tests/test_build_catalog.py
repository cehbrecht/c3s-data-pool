"""Convert synthetic CMIP6 inventory rows without accessing the source pool."""

import csv
import gzip
from pathlib import Path

import pytest

from c3s_data_pool.build_catalog import FACETS
from c3s_data_pool.cli import main

ROOT = "/work/ik1017/C3SCMIP6/data/c3s-cmip6"
DIRECTORY = "ScenarioMIP/MOHC/UKESM1-0-LL/ssp245/r1i1p1f2/Amon/ts/gn/v20190507"
COLUMNS = ["ds_id", "path", "size", "mip_era", *FACETS, "start_time", "end_time", "bbox", "level"]


def write_csv(path, columns, rows):
    opener = gzip.open if path.name.endswith(".gz") else open
    with opener(path, "wt", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def read_csv(path):
    opener = gzip.open if path.name.endswith(".gz") else open
    with opener(path, "rt", newline="") as stream:
        reader = csv.DictReader(stream)
        return reader.fieldnames, list(reader)


@pytest.fixture
def conversion(tmp_path):
    template = tmp_path / "template.csv.gz"
    inventory = tmp_path / "inventory.csv"
    output = tmp_path / "candidate.csv.gz"
    old = dict.fromkeys(COLUMNS, "")
    old.update(zip(FACETS, DIRECTORY.split("/"), strict=True))
    old.update(
        ds_id="c3s-cmip6." + DIRECTORY.replace("/", "."),
        path=f"{DIRECTORY}/old.nc",
        size="12345",
        mip_era="c3s-cmip6",
        start_time="2015-01-16T00:00:00",
        end_time="2049-12-16T00:00:00",
        bbox="0.94, -89.38, 359.06, 89.38",
    )
    write_csv(template, COLUMNS, [old])
    entries = [
        dict(
            path=f"{ROOT}/{DIRECTORY}/old.nc",
            size="12345",
            mode="33188",
            last_db_update="2026-12-09 00:00:00",
        ),
        dict(
            path=f"{ROOT}/{DIRECTORY}/new.nc",
            size="23456",
            mode="33060",
            last_db_update="2026-12-09 00:00:00",
        ),
    ]
    write_csv(inventory, ["path", "size", "mode", "last_db_update"], entries)
    config = tmp_path / "config.toml"
    config.write_text(f'[collections.c3s-cmip6]\ntarget = "{ROOT}"\ncatalog = "template.csv.gz"\n')
    args = [
        "build-catalog",
        "--config",
        str(config),
        "--collection",
        "c3s-cmip6",
        "--inventory",
        str(inventory),
        "--output",
        str(output),
    ]
    return args, template, inventory, output, old, entries


def test_preserve_schema_and_old_metadata_generate_new_facets(conversion, capsys):
    args, template, inventory, output, old, _ = conversion
    inputs = (template.read_bytes(), inventory.read_bytes())
    assert main(args) == 0
    columns, rows = read_csv(output)
    assert columns == COLUMNS
    assert rows[0] == old
    assert rows[1]["path"] == f"{DIRECTORY}/new.nc"
    assert rows[1]["ds_id"] == old["ds_id"]
    assert rows[1]["mip_era"] == "c3s-cmip6"
    assert rows[1]["size"] == "23456"
    assert all(rows[1][key] == old[key] for key in FACETS)
    assert all(rows[1][key] == "" for key in ("start_time", "end_time", "bbox", "level"))
    assert inputs == (template.read_bytes(), inventory.read_bytes())
    logs = capsys.readouterr().err
    assert "metadata_reused=1 new_files=1" in logs
    assert "unresolved_rows=1" in logs
    assert "last_db_update=2026-12-09 00:00:00" in logs


def test_changed_size_does_not_reuse_rich_metadata(conversion):
    args, _, inventory, output, _, entries = conversion
    entries[0]["size"] = "54321"
    write_csv(inventory, list(entries[0]), entries)
    assert main(args) == 0
    _, rows = read_csv(output)
    assert rows[0]["size"] == "54321"
    assert rows[0]["bbox"] == ""
    assert rows[0]["start_time"] == ""


def test_all_versions_retained_and_order_preserved(conversion):
    args, _, inventory, output, _, entries = conversion
    entries.append({**entries[0], "path": entries[0]["path"].replace("v20190507", "v20260101")})
    write_csv(inventory, list(entries[0]), entries[::-1])
    assert main(args) == 0
    _, rows = read_csv(output)
    assert rows[0]["version"] == "v20260101"
    assert rows[-1]["version"] == "v20190507"
    assert rows[0]["ds_id"].endswith(".v20260101")


def test_zero_sizes_preserved_with_warning(conversion, capsys):
    args, _, inventory, output, _, entries = conversion
    entries[1]["size"] = "0"
    write_csv(inventory, list(entries[0]), entries)
    assert main(args) == 0
    assert read_csv(output)[1][1]["size"] == "0"
    assert "includes 1 zero-byte files" in capsys.readouterr().err


def test_plain_csv_with_explicit_options(conversion, tmp_path):
    _, template, inventory, _, _, _ = conversion
    output = tmp_path / "candidate.csv"
    assert (
        main(
            [
                "build-catalog",
                "--target",
                ROOT,
                "--template",
                str(template),
                "--inventory",
                str(inventory),
                "--output",
                str(output),
            ]
        )
        == 0
    )
    assert read_csv(output)[0] == COLUMNS


def test_existing_output_refused(conversion):
    args, _, _, output, _, _ = conversion
    output.write_bytes(b"original")
    assert main(args) == 2
    assert output.read_bytes() == b"original"


@pytest.mark.parametrize(
    "kind", ["duplicate", "outside", "traversal", "latest", "non-cmip6", "no-version", "empty"]
)
def test_invalid_inventory_no_partial_output(conversion, kind):
    args, _, inventory, output, _, entries = conversion
    if kind == "duplicate":
        entries.append(entries[0])
    elif kind == "outside":
        entries[1]["path"] = "/outside/file.nc"
    elif kind == "traversal":
        entries[1]["path"] = f"{ROOT}/../file.nc"
    elif kind == "latest":
        entries[1]["path"] = entries[1]["path"].replace("v20190507", "latest")
    elif kind == "non-cmip6":
        entries[1]["path"] = f"{ROOT}/output1/model/file.nc"
    elif kind == "no-version":
        entries[1]["path"] = entries[1]["path"].replace("v20190507", "v1")
    else:
        entries = []
    write_csv(inventory, ["path", "size", "mode", "last_db_update"], entries)
    assert main(args) == 1
    assert not output.exists()
    assert not list(output.parent.glob(".c3s-create-*"))


@pytest.mark.parametrize(
    "field,value", [("ds_id", "wrong"), ("variable_id", "pr"), ("mip_era", ""), ("size", "unknown")]
)
def test_inconsistent_template_rejected(conversion, field, value):
    args, template, _, output, old, _ = conversion
    write_csv(template, COLUMNS, [{**old, field: value}])
    assert main(args) == 1
    assert not output.exists()


def test_conflicting_template_duplicate_rejected(conversion):
    args, template, _, output, old, _ = conversion
    write_csv(template, COLUMNS, [old, {**old, "bbox": "different"}])
    assert main(args) == 1
    assert not output.exists()


def test_extra_template_columns_preserved(conversion):
    args, template, _, output, old, _ = conversion
    columns = ["extra", *COLUMNS]
    write_csv(template, columns, [{"extra": "preserve me", **old}])
    assert main(args) == 0
    actual, rows = read_csv(output)
    assert actual == columns
    assert rows[0]["extra"] == "preserve me"
    assert rows[1]["extra"] == ""


def test_log_must_not_modify_inputs(conversion):
    args, template, _, output, _, _ = conversion
    before = template.read_bytes()
    assert main([*args, "--log-file", str(template)]) == 2
    assert template.read_bytes() == before
    assert not output.exists()


def test_no_remote_data_or_stat_calls(conversion, monkeypatch):
    args, _, _, output, _, _ = conversion
    real_stat = Path.stat

    def checked_stat(path, *args, **kwargs):
        assert not str(path).startswith("/work/")
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", checked_stat)
    assert main(args) == 0
    assert output.exists()
