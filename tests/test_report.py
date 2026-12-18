import json
from datetime import datetime
from pathlib import Path
from subprocess import CompletedProcess

import pytest

from c3s_data_pool.cli import main
from c3s_data_pool.report import read_summary

CONFIG = Path(__file__).resolve().parents[1] / "config/dkrz.toml"
SIZES = {
    "C3SCMIP5": (41322285373052, 229599),
    "C3SCMIP6": (58241435571451, 447552),
    "C3SCMIP6_DECADAL": (9743553851294, 186893),
    "C3SCORDEX": (249652519892910, 623249),
    "C3SATLAS": (544280186296, 930),
    "C3S-CICA-ATLAS": (6116679001053, 2601),
}


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_report(monkeypatch, capsys, fmt):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        root = command[1]
        size, paths = SIZES[Path(root).name]
        day = 16 if len(calls) == 1 else 17
        output = f"""
│ path_like │ last_db_update │ sum_size │ sum_size_human │ count_paths │
│ {root} │ 2026-12-{day} 00:00:00 │ {size} │ 0.1 TiB │ {paths} │
│ full_sub_dir │ last_db_update │ sum_size │ sum_size_human │ count_paths │
│ {root}data │ 2026-12-{day} 00:00:00 │ {size} │ 0.1 TiB │ {paths} │
Query took 1.42 seconds.
"""
        return CompletedProcess(command, 0, output, "")

    monkeypatch.setattr("subprocess.run", run)
    args = ["report", "--config", str(CONFIG)]
    assert main(args + (["--format", fmt] if fmt == "json" else [])) == 0
    assert calls == [["limscaup-du", f"/work/ik1017/{name}/"] for name in SIZES]
    out, err = capsys.readouterr()
    assert not err
    if fmt == "json":
        report = json.loads(out)
        assert datetime.fromisoformat(report["generated_at"]).tzinfo
        assert report["total"] == {
            "sum_size": 365620753876056,
            "count_paths": sum(n for _, n in SIZES.values()),
        }
        assert report["pools"]["C3SCMIP5"]["last_db_update"] == "2026-12-16 00:00:00"
        assert report["pools"]["C3SCMIP6"]["sum_size"] == 58241435571451
    else:
        assert "365.62" in out and "447,552" in out
        assert "2026-12-16" in out and "2026-12-17" in out
        assert "Query took" not in out


@pytest.mark.parametrize(
    "data", ["", 'a = "/"', 'a = "relative"', 'a = "/work/*"', 'a="/work/a"\nb="/work/a/sub"']
)
def test_bad_config(tmp_path, data, capsys):
    config = tmp_path / "report.toml"
    config.write_text("[report.pools]\n" + data)
    assert main(["report", "--config", str(config)]) == 2
    assert not capsys.readouterr().out


@pytest.mark.parametrize("status", [0, 1])
def test_query_failure(monkeypatch, capsys, status):
    monkeypatch.setattr(
        "subprocess.run", lambda *a, **kw: CompletedProcess(a, status, "", "unavailable")
    )
    assert main(["report", "--config", str(CONFIG), "--format", "json"]) == 1
    out, err = capsys.readouterr()
    assert not out
    assert "C3SCMIP5" in err


def test_reject_ambiguous_or_malformed_summary():
    row = "│ /pool/ │ 2026-12-17 00:00:00 │ 123 │ 123 bytes │ 1 │"
    for output in (
        row + "\n" + row,
        row.replace("123", "NULL"),
        row.replace("/pool/", "/pool/sub"),
    ):
        with pytest.raises(ValueError):
            read_summary(output, "/pool/")
