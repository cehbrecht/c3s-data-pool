"""Optional NetCDF integration test for the read-only Levante comparison."""

import io
import runpy
from pathlib import Path
from unittest.mock import Mock

import pytest

netcdf = pytest.importorskip("netCDF4")


def make_file(path, values, title):
    with netcdf.Dataset(path, "w") as ds:
        ds.title = title
        ds.createDimension("time", 3)
        ds.createVariable("time", "i4", ("time",))[:] = [1, 2, 3]
        ds.createVariable("x", "f4", ("time",), fill_value=-99)[:] = values


def test_read_only_comparison(tmp_path, monkeypatch):
    script = Path(__file__).resolve().parents[1] / "scripts/compare_giss.py"
    api = runpy.run_path(str(script))
    monkeypatch.chdir(tmp_path)
    root = tmp_path / "pool"
    key = api["FILES"][0][:3]
    local = root / api["relative_path"](*key)
    local.parent.mkdir(parents=True)
    remote = tmp_path / "remote.nc"
    report = tmp_path / "metadata.diff"
    make_file(local, [1, 2, -99], "local")
    original = local.read_bytes()
    make_file(remote, [1, 2, -99], "remote")
    assert api["compare"](local, remote, report) == (True, [])
    assert "global:title" in report.read_text()
    make_file(remote, [1, 3, 4], "remote")
    assert api["compare"](local, remote, report) == (True, ["x"])
    data = remote.read_bytes()
    record = (*key, len(data), api["checksum"](remote), api["checksum"](local))
    namespace = api["main"].__globals__
    monkeypatch.setitem(namespace, "ROOT", root)
    monkeypatch.setitem(namespace, "FILES", [record])
    connect = Mock()
    monkeypatch.setitem(namespace, "HTTPConnection", connect)
    connection = connect.return_value

    def response():
        stream = io.BytesIO(data)
        stream.status = 200
        return stream

    connection.getresponse.side_effect = response
    assert api["main"]() == 1
    connect.assert_called_once_with("134.157.240.31", timeout=120)
    connection.request.assert_called_once_with(
        "GET", "/thredds/fileServer/esg_c3s-cmip6/" + api["relative_path"](*key)
    )
    data = bytes(len(data))
    assert api["main"]() == 2
    assert len(list(tmp_path.glob("giss-comparison-*/*.nc"))) == 1
    assert local.read_bytes() == original


def test_refuse_redirect(tmp_path, monkeypatch):
    api = runpy.run_path(str(Path(__file__).resolve().parents[1] / "scripts/compare_giss.py"))
    connect = Mock()
    monkeypatch.setitem(api["download"].__globals__, "HTTPConnection", connect)
    response = io.BytesIO()
    response.status = 302
    response.getheader = lambda key: "https://data.mips.climate.copernicus.eu/file.nc"
    connect.return_value.getresponse.return_value = response
    with pytest.raises(ValueError, match="redirect not followed"):
        api["download"]("file.nc", tmp_path / "file.nc", 10, "0" * 64)
    connect.return_value.request.assert_called_once()
    assert not list(tmp_path.iterdir())
