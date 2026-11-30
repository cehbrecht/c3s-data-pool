"""Explicit recovery of manifest-listed missing or empty NetCDF files."""

import argparse
import csv
import gzip
import logging
import os
import stat
import tempfile
import zlib
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import urlopen

from .cache import cache_catalog
from .catalog import catalog_reader, open_catalog, relative_path
from .config import catalog_location
from .output import RunOutput
from .pool import destination_stat, prepare_destination
from .progress import Heartbeat

LOG = logging.getLogger("c3s-data-pool")
CHUNK_SIZE = 1024 * 1024


def netcdf_header(header):
    return header[:4] in (b"CDF\x01", b"CDF\x02", b"CDF\x05") or header == b"\x89HDF\r\n\x1a\n"


def read_manifest(path):
    records = []
    seen = set()
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for row in catalog_reader(stream, required=("path", "size", "url")):
            if None in row or any(value is None for value in row.values()):
                raise ValueError("recovery row does not match header")
            relative = relative_path(row["path"])
            size = int(row["size"])
            url = urlsplit(row["url"])
            if size <= 0 or url.scheme not in {"http", "https"} or not url.hostname:
                raise ValueError("recovery entries require a positive size and HTTP(S) URL")
            if relative in seen:
                raise ValueError(f"duplicate recovery path: {relative}")
            seen.add(relative)
            records.append({"path": relative, "size": size, "url": row["url"]})
    if not records:
        raise ValueError("empty recovery manifest")
    return records


def recover_file(root, record):
    """Replace only a zero-byte inode, using a complete independent download."""
    relative, size = record["path"], record["size"]
    destination = root / relative
    before = destination_stat(root, relative)
    if before is not None and before.st_size:
        if before.st_size != size:
            raise ValueError(f"refusing to overwrite non-empty file: {destination}")
        with destination.open("rb") as stream:
            if not netcdf_header(stream.read(8)):
                raise ValueError(f"existing file lacks a NetCDF/HDF5 header: {destination}")
        LOG.info("existing file retained (size/header match): %s", destination)
        return False
    prepare_destination(root, relative)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=destination.parent, prefix=".c3s-recovery-", suffix=".part", delete=False
        ) as output:
            temporary = Path(output.name)
            LOG.info("downloading %s -> %s expected_bytes=%d", record["url"], destination, size)
            with urlopen(record["url"], timeout=60) as response:
                length = response.headers.get("Content-Length")
                if length is not None and int(length) != size:
                    raise ValueError(f"remote size differs: expected={size} actual={length}")
                header = response.read(8)
                if not netcdf_header(header):
                    raise ValueError("download lacks a NetCDF/HDF5 header")
                output.write(header)
                copied = len(header)
                while chunk := response.read(CHUNK_SIZE):
                    copied += len(chunk)
                    if copied > size:
                        raise ValueError("download exceeds expected size")
                    output.write(chunk)
            if copied != size:
                raise ValueError(f"download size mismatch: expected={size} actual={copied}")
            output.flush()
            os.fchmod(output.fileno(), stat.S_IMODE(before.st_mode) & 0o777 if before else 0o644)
            os.fsync(output.fileno())
        current = destination_stat(root, relative)
        if before is None:
            os.link(temporary, destination, follow_symlinks=False)
        else:
            if current is None or (current.st_dev, current.st_ino, current.st_size) != (
                before.st_dev,
                before.st_ino,
                0,
            ):
                raise ValueError("destination changed during download; refusing replacement")
            # Replace the empty directory entry, never write through its shared inode.
            os.replace(temporary, destination)
        LOG.info("recovered file: %s bytes=%d", destination, size)
        return True
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def patched_catalog(catalog, output, records):
    """Prepare a new catalog changing only the manifest-listed sizes."""
    sizes = {str(record["path"]): record["size"] for record in records}
    found = set()
    temporary = None
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            dir=output.parent, prefix=".c3s-catalog-", suffix=".part", delete=False
        ) as pending:
            temporary = Path(pending.name)
        opener = gzip.open if output.name.endswith(".gz") else open
        with (
            open_catalog(catalog) as source,
            opener(temporary, "wt", encoding="utf-8", newline="") as destination,
        ):
            reader = catalog_reader(source)
            writer = csv.DictWriter(destination, fieldnames=reader.fieldnames)
            writer.writeheader()
            for row in reader:
                if None in row or any(value is None for value in row.values()):
                    raise ValueError("catalog row does not match header")
                if row["path"] in sizes:
                    size = sizes[row["path"]]
                    if int(row["size"]) not in (0, size):
                        raise ValueError(f"unexpected catalog size for {row['path']}")
                    row["size"] = str(size)
                    found.add(row["path"])
                writer.writerow(row)
        if found != sizes.keys():
            raise ValueError(f"recovery paths absent from catalog: {sorted(sizes.keys() - found)}")
        with temporary.open("rb+") as pending:
            os.fsync(pending.fileno())
        os.link(temporary, output, follow_symlinks=False)
        LOG.info("corrected local catalog written: %s; updated paths=%d", output, len(found))
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def run_recovery(args, records, root, output):
    LOG.info(
        "mode=%s target=%s manifest=%s",
        "apply" if args.apply else "dry-run",
        root,
        args.manifest,
    )
    with Heartbeat("recovery") as heartbeat:
        failed = 0
        for index, record in enumerate(records):
            heartbeat.update(
                "recovering file" if args.apply else "checking destination",
                root / record["path"],
                completed=index,
                total=len(records),
            )
            try:
                if args.apply:
                    recover_file(root, record)
                else:
                    info = destination_stat(root, record["path"])
                    if info is not None and info.st_size not in (0, record["size"]):
                        raise ValueError("non-empty destination has unexpected size")
                    LOG.info(
                        "would recover/check %s expected_bytes=%d",
                        root / record["path"],
                        record["size"],
                    )
            except (OSError, ValueError, RuntimeError) as exc:
                failed += 1
                LOG.error("recovery failed %s: %s", record["path"], exc)
        if args.apply and not failed:
            heartbeat.update(
                "updating catalog", args.catalog, completed=len(records), total=len(records)
            )
            location = cache_catalog(catalog_location(args.catalog, Path.cwd()))
            patched_catalog(location, output, records)
        LOG.info("recovery summary: entries=%d failures=%d", len(records), failed)
    return 1 if failed else 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--target", required=True, type=Path)
    parser.add_argument("--catalog", required=True)
    parser.add_argument("--output-catalog", required=True, type=Path)
    parser.add_argument("--log-file", type=Path)
    parser.add_argument("--apply", action="store_true", help="recover files; otherwise dry-run")
    args = parser.parse_args(argv)
    root = args.target.expanduser().absolute()
    output = args.output_catalog.expanduser().absolute()
    try:
        records = read_manifest(args.manifest)
        if not output.name.endswith((".csv", ".csv.gz")):
            raise ValueError("output catalog must end in .csv or .csv.gz")
        if output.exists() or output.is_symlink():
            raise FileExistsError(f"output catalog already exists: {output}")
        if args.log_file:
            protected = [output, args.manifest, *(root / row["path"] for row in records)]
            if not args.catalog.startswith("https://"):
                protected.append(Path(args.catalog))
            log_path = args.log_file.expanduser()
            for path in protected:
                if log_path.resolve() == path.expanduser().resolve() or (
                    log_path.exists()
                    and path.expanduser().exists()
                    and log_path.samefile(path.expanduser())
                ):
                    raise ValueError("log file must differ from catalogs, manifest and data files")
        with RunOutput(args.log_file, "recovery", silent=True):
            try:
                return run_recovery(args, records, root, output)
            except KeyboardInterrupt:
                LOG.error("recovery interrupted; completed files retained, rerun to resume")
                return 130
            except (OSError, ValueError, RuntimeError, csv.Error, EOFError, zlib.error) as exc:
                LOG.error("recovery failed: %s", exc)
                return 1
    except KeyboardInterrupt:
        LOG.error("recovery interrupted; completed files retained, rerun to resume")
        return 130
    except (OSError, ValueError, RuntimeError, csv.Error, EOFError) as exc:
        LOG.error("recovery failed: %s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
