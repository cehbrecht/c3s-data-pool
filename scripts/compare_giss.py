"""Read-only comparison of four CMIP6 files flagged by Levante job 29920586.

Run from the repository root on Levante:
    .conda-env/bin/python scripts/compare_giss.py

Exit codes: 0 identical, 1 byte differences, 2 incomplete comparison.
"""

import difflib
import hashlib
import sys
import tempfile
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path

import netCDF4
import numpy as np

ROOT = Path("/work/ik1017/C3SCMIP6/data/c3s-cmip6")
IPSL_HOST = "134.157.240.31"
BASE_PATH = "/thredds/fileServer/esg_c3s-cmip6/"
# manifest_C3S_CMIP6_20261218.tar.gz and the corresponding SHA-256 from job 29920586
# experiment, variable, time range, bytes, IPSL digest, DKRZ digest
FILES = [
    (
        "ssp245",
        "rlds",
        "201501-205012",
        22425340,
        "1426ce25e1a18c85fb5010933955f95e7a0fc40221881f56e9aee29760d542c4",
        "ea424135e8b99ea43eb023ead0463c91ede19647db70e7c7090bd41d15ed1bfb",
    ),
    (
        "ssp245",
        "rlds",
        "205101-210012",
        31138492,
        "5513f7c2f4a91579ec902986cd986fed3000bc0341399c93f72feb7a1bbcf602",
        "e204ffd544171f52757c97abdf9a805a1516fb9d422bcb82b6df79bc8e240f48",
    ),
    (
        "ssp585",
        "hurs",
        "201501-205012",
        22425144,
        "50d1dd99856d607ab5d601b01d3fc4d1834f1f929572c7536239b540cd3e6abb",
        "78df94e52fdb878259c821b48a2464c01d799c933e9ee854a201401b3edfce32",
    ),
    (
        "ssp585",
        "hurs",
        "205101-210012",
        31138296,
        "21db1ac01860b276a9d6dd7448b032058bd74deac5c145c55421dcb4aa98cd8d",
        "6ee27f002bf8ea956e8c3eea51b0dbff13e9cefe0aac235ae0cf5af5288bdd4e",
    ),
]


def relative_path(experiment, variable, period):
    return (
        f"ScenarioMIP/NASA-GISS/GISS-E2-1-G/{experiment}/r1i1p1f2/Amon/{variable}/gn/v20200115/"
        f"{variable}_Amon_GISS-E2-1-G_{experiment}_r1i1p1f2_gn_{period}.nc"
    )


def checksum(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def download(relative, dest, size, expected, emit=print):
    part = dest.with_suffix(".part")
    # Connect directly, ignoring proxy environment variables and refusing redirects.
    path = BASE_PATH + relative
    emit(f"GET http://{IPSL_HOST}{path}")
    with closing(HTTPConnection(IPSL_HOST, timeout=120)) as connection:
        connection.request("GET", path)
        with connection.getresponse() as response:
            if response.status != 200:
                location = response.getheader("Location")
                raise ValueError(
                    f"IPSL HTTP {response.status}, redirect not followed: {location}"
                    if location
                    else f"IPSL HTTP {response.status}"
                )
            with part.open("xb") as stream:
                while chunk := response.read(1024 * 1024):
                    if stream.tell() + len(chunk) > size:
                        raise ValueError(f"download exceeds expected {size} bytes")
                    stream.write(chunk)
    digest = checksum(part)
    emit(f"IPSL bytes={part.stat().st_size} sha256={digest}")
    if part.stat().st_size != size or digest != expected:
        raise ValueError(f"unverified download, expected bytes={size} sha256={expected}")
    part.rename(dest)


def metadata(ds):
    yield f"format {ds.file_format}"
    for name, dim in sorted(ds.dimensions.items()):
        yield f"dimension {name} length={len(dim)} unlimited={dim.isunlimited()}"
    for name, obj in [("global", ds), *sorted(ds.variables.items())]:
        if obj is not ds:
            yield f"variable {name} {obj.dtype} {obj.dimensions} {obj.chunking()} {obj.filters()}"
        for key in sorted(obj.ncattrs()):
            yield f"{name}:{key} = {obj.getncattr(key)!r}"


def compare(local, remote, report, emit=print):
    with netCDF4.Dataset(local, "r") as a, netCDF4.Dataset(remote, "r") as b:
        if a.groups or b.groups:
            raise ValueError("unexpected nested NetCDF groups")
        diff = list(
            difflib.unified_diff(list(metadata(a)), list(metadata(b)), "DKRZ", "IPSL", lineterm="")
        )
        report.write_text("".join(line + "\n" for line in diff), encoding="utf-8")
        emit(f"metadata_diff={bool(diff)} report={report.name}")
        changed = []
        # All four files are small. Compare decoded arrays including coordinates and masks.
        for name in sorted(a.variables.keys() | b.variables.keys()):
            x, y = a.variables.get(name), b.variables.get(name)
            if x is None or y is None or x.dimensions != y.dimensions or x.shape != y.shape:
                emit(f"{name}: missing variable or incompatible dimensions")
                changed.append(name)
                continue
            left, right = np.ma.asarray(x[...]), np.ma.asarray(y[...])
            lm, rm = np.ma.getmaskarray(left), np.ma.getmaskarray(right)
            valid = ~(lm | rm)
            u, v = left.data[valid], right.data[valid]
            same = np.equal(u, v)
            numeric = u.dtype.kind in "iuf" and v.dtype.kind in "iuf"
            if numeric:
                same |= np.isnan(u) & np.isnan(v)
            masks = np.count_nonzero(lm != rm)
            count = np.count_nonzero(~same)
            if masks or count:
                changed.append(name)
                emit(f"{name}: mask_differences={masks} value_differences={count}")
                if count:
                    i = np.flatnonzero(~same)[0]
                    emit(f"  first differing valid pair DKRZ={u[i]} IPSL={v[i]}")
                    if numeric:
                        delta = np.abs(u[~same].astype(float) - v[~same].astype(float))
                        emit(f"  max_abs_difference={delta.max()}")
        emit(f"decoded_variables_different={changed}")
        return bool(diff), changed


def main():
    if Path.cwd().resolve().is_relative_to(ROOT.resolve()):
        sys.exit("Run from outside the CMIP6 pool")
    out = Path(tempfile.mkdtemp(prefix="giss-comparison-", dir=Path.cwd()))
    with (out / "comparison.log").open("x", encoding="utf-8") as log:

        def emit(message):
            print(message, flush=True)
            print(message, file=log, flush=True)

        return run_comparison(out, emit)


def run_comparison(out, emit):
    emit(f"Results: {out}")
    errors = differences = 0
    for exp, var, period, size, expected, scanned in FILES:
        relative = relative_path(exp, var, period)
        local = ROOT / relative
        dest = out / local.name
        emit(f"\n{relative}")
        try:
            download(relative, dest, size, expected, emit)
            if (
                local.is_symlink()
                or not local.is_file()
                or not local.resolve().is_relative_to(ROOT.resolve())
            ):
                raise ValueError("expected a regular file inside the DKRZ target")
            actual = checksum(local)
            emit(
                f"DKRZ bytes={local.stat().st_size} sha256={actual} matches_scan={actual == scanned}"
            )
            if actual != expected:
                differences += 1
            meta, variables = compare(local, dest, dest.with_suffix(".diff"), emit)
            emit(
                f"RESULT {local.name} bytes_equal={actual == expected} metadata_equal={not meta} decoded_arrays_equal={not variables}"
            )
        except Exception as exc:
            errors += 1
            emit(f"ERROR {relative}: {exc}")
    emit(
        f"\nfiles={len(FILES)} completed={len(FILES) - errors} byte_mismatches={differences} errors={errors}"
    )
    return 2 if errors else int(bool(differences))


if __name__ == "__main__":
    sys.exit(main())
