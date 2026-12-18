"""Export indexed NetCDF file metadata using the external limscaup-find tool."""

import csv
import logging
import os
import random
import shlex
import stat
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from .catalog import relative_path
from .config import inventory_target
from .output import RunOutput
from .progress import Heartbeat

LOG = logging.getLogger("c3s-data-pool")


def sample_size(value):
    number = int(value)
    if number <= 0:
        raise ValueError("sample size must be positive")
    return number


def add_inventory_parser(commands):
    sub = commands.add_parser("inventory", help="export indexed NetCDF metadata with limscaup-find")
    add_query_options(sub)
    action = sub.add_mutually_exclusive_group(required=True)
    action.add_argument("--output", type=Path, help="new local inventory .csv file")
    action.add_argument(
        "--verify",
        type=Path,
        metavar="CSV",
        help="sample live sizes from an existing inventory; no LimScaup query",
    )
    sub.add_argument(
        "--sample-size",
        type=sample_size,
        metavar="N",
        help="number of live file checks for --verify (default: 10)",
    )


def add_query_options(sub):
    sub.add_argument("--config", type=Path)
    sub.add_argument("--collection", help="collection whose target to query")
    sub.add_argument(
        "--target", type=Path, help="explicit target, overriding the collection target"
    )
    sub.add_argument("--subdir", help="relative subtree, e.g. ScenarioMIP")
    sub.add_argument("--log-file", type=Path)
    sub.add_argument("--batch", action="store_true", help="default to silent console output")
    verbosity = sub.add_mutually_exclusive_group()
    verbosity.add_argument("--verbose", action="store_true")
    verbosity.add_argument("--silent", action="store_true")


def inventory_rows(filename, target=None):
    """Read and validate metadata without stat calls against the data pool."""
    with filename.open(newline="", encoding="utf-8-sig") as stream:
        reader = csv.DictReader(stream, strict=True)
        if not reader.fieldnames or not {"path", "size"}.issubset(reader.fieldnames):
            raise ValueError("LimScaup CSV must contain path and size columns")
        if len(set(reader.fieldnames)) != len(reader.fieldnames):
            raise ValueError("LimScaup CSV has duplicate columns")
        for rows, row in enumerate(reader, 1):
            if None in row or any(value is None for value in row.values()):
                raise ValueError(f"inventory row {rows}: malformed CSV row")
            path = Path(row["path"])
            if not path.is_absolute():
                raise ValueError(f"inventory row {rows}: expected an absolute path")
            try:
                relative = path.relative_to(target if target is not None else path.anchor)
                relative_path(str(relative))
            except ValueError as exc:
                raise ValueError(f"inventory row {rows}: path outside target or invalid") from exc
            if path.suffix != ".nc" or "latest" in relative.parts:
                raise ValueError(f"inventory row {rows}: unexpected file path {path}")
            size = row["size"]
            if not size.isascii() or not size.isdigit():
                raise ValueError(f"inventory row {rows}: size must be a non-negative integer")
            if "mode" in row:
                try:
                    regular = int(row["mode"]) & 0o170000 == 0o100000
                except ValueError as exc:
                    raise ValueError(f"inventory row {rows}: invalid POSIX mode") from exc
                if not regular:
                    raise ValueError(f"inventory row {rows}: expected a regular file")
            yield row


def validate_inventory(filename, target):
    """Check export structure and scope, without stat calls against the data pool."""
    rows = 0
    indexed_bytes = 0
    zero_sizes = 0
    snapshots = set()
    for rows, row in enumerate(inventory_rows(filename, target), 1):
        indexed_bytes += int(row["size"])
        zero_sizes += int(row["size"]) == 0
        if row.get("last_db_update"):
            snapshots.add(row["last_db_update"])
    return rows, indexed_bytes, zero_sizes, snapshots


def verify_inventory(filename, target=None, limit=10):
    """Reservoir-sample a reproducible spread of rows, then stat only that sample."""
    sample = []
    randomizer = random.Random(0)
    total = 0
    with Heartbeat("inventory-verify") as heartbeat:
        heartbeat.update("selecting sample", filename)
        for total, row in enumerate(inventory_rows(filename, target), 1):
            if total % 10000 == 0:
                heartbeat.update("selecting sample", filename, total)
            if len(sample) < limit:
                sample.append((total, row))
            else:
                slot = randomizer.randrange(total)
                if slot < limit:
                    sample[slot] = (total, row)
        LOG.info(
            "sample check only: selected=%s inventory_rows=%s; no checksums or LimScaup query",
            len(sample),
            total,
        )
        failures = 0
        for checked, (row_number, row) in enumerate(sorted(sample), 1):
            path = Path(row["path"])
            expected = int(row["size"])
            heartbeat.update("checking sampled file", path, checked - 1, len(sample))
            try:
                actual = path.stat()
                if not stat.S_ISREG(actual.st_mode):
                    raise ValueError("not a regular file")
                if actual.st_size != expected:
                    raise ValueError(f"size mismatch: indexed={expected} actual={actual.st_size}")
                LOG.info(
                    "sample OK row=%s indexed=%s actual=%s path=%s",
                    row_number,
                    expected,
                    actual.st_size,
                    path,
                )
            except (OSError, ValueError) as exc:
                failures += 1
                LOG.error("sample failed row=%s path=%s: %s", row_number, path, exc)
        if not total:
            LOG.error("cannot verify an empty inventory")
            failures += 1
        LOG.info(
            "inventory sample summary: inventory_rows=%s checked=%s matched=%s failures=%s",
            total,
            len(sample),
            len(sample) - failures if total else 0,
            failures,
        )
    return 1 if failures else 0


def run_find(command):
    LOG.info("query_started_utc=%s", datetime.now(timezone.utc).isoformat())
    LOG.info("command=%s", shlex.join(command))
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    for label, content in (("stdout", result.stdout), ("stderr", result.stderr)):
        for line in content.splitlines():
            LOG.info("limscaup %s: %s", label, line)
    if result.returncode:
        LOG.error("limscaup-find failed with exit status %s", result.returncode)
        return 1
    return 0


def export_inventory(target, output):
    """Save the raw successful export atomically; retain all metadata columns."""
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".c3s-inventory-", dir=output.parent) as directory:
        temporary = Path(directory) / "inventory.csv"
        command = [
            "limscaup-find",
            f"{target}/*.nc",
            "--add",
            "size",
            "--add",
            "mode",
            "--filter",
            "(mode & 61440) = 32768 AND NOT contains(path, '/latest/')",
            "--save",
            str(temporary),
        ]
        with Heartbeat("inventory") as heartbeat:
            heartbeat.update("querying LimScaup", target)
            if run_find(command):
                return 1
            heartbeat.update("validating export", temporary)
            rows, size, zero_sizes, snapshots = validate_inventory(temporary, target)
        LOG.info(
            "last_db_update=%s",
            ", ".join(sorted(snapshots)) or "not supplied in CSV; see query output",
        )
        LOG.warning(
            "indexed sizes are not verified exact byte counts; no source files were inspected"
        )
        if not rows:
            LOG.warning("inventory is empty; check target, access and index freshness")
        # A racing writer cannot replace an existing output through this publication.
        os.link(temporary, output)
        LOG.info(
            "inventory summary: files=%s indexed_bytes=%s zero_sizes=%s output=%s",
            rows,
            size,
            zero_sizes,
            output,
        )
    return 0


def run_inventory(args):
    try:
        target = None
        if args.verify is None or any(
            value is not None for value in (args.config, args.collection, args.target)
        ):
            target = inventory_target(args.config, args.collection, args.target)
        if args.subdir is not None:
            if target is None:
                raise ValueError("--subdir requires a configured or explicit target")
            target = target / relative_path(args.subdir)
        if args.verify is None and args.sample_size is not None:
            raise ValueError("--sample-size requires --verify")
        output = (args.verify if args.verify is not None else args.output).expanduser().absolute()
        if output.suffix != ".csv":
            raise ValueError("inventory file must be a .csv file")
        if args.verify is None and (output.exists() or output.is_symlink()):
            raise ValueError(f"output already exists: {output}")
        if args.verify is None and output.resolve().is_relative_to(target):
            raise ValueError("save the inventory outside the queried data subtree")
        if args.config is not None and output.resolve() == args.config.resolve():
            raise ValueError("output must differ from config")
        if args.log_file is not None:
            log = args.log_file.expanduser().resolve()
            protected = [output]
            if args.config is not None:
                protected.append(args.config)
            if any(
                log == path.resolve() or (log.exists() and path.exists() and log.samefile(path))
                for path in protected
            ):
                raise ValueError("log file must differ from config and output")
            if target is not None and log.is_relative_to(target):
                raise ValueError("log file must be outside the queried data subtree")
        else:
            state = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
            if target is not None and (state / "c3s-data-pool/logs").resolve().is_relative_to(
                target
            ):
                raise ValueError("default log directory must be outside the queried data subtree")
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"Cannot configure inventory: {exc}", file=sys.stderr)
        return 2
    verbose = args.verbose or (not args.batch and not args.silent)
    try:
        with RunOutput(
            args.log_file, "inventory", verbose=verbose, silent=not verbose
        ) as logging_output:
            LOG.info(
                "mode=%s target=%s %s=%s",
                "inventory-verify" if args.verify is not None else "inventory",
                target or "not specified",
                "input" if args.verify is not None else "output",
                output,
            )
            try:
                if args.verify is not None:
                    code = verify_inventory(output, target, args.sample_size or 10)
                else:
                    code = export_inventory(target, output)
            except FileNotFoundError as exc:
                LOG.error(
                    "inventory failed: %s%s",
                    exc,
                    "; limscaup-find must be available on PATH" if args.verify is None else "",
                )
                code = 1
            except (OSError, ValueError, csv.Error) as exc:
                LOG.error("inventory failed: %s", exc)
                code = 1
            except KeyboardInterrupt:
                LOG.error(
                    "inventory interrupted; verification is incomplete"
                    if args.verify is not None
                    else "inventory interrupted; output was not published"
                )
                code = 130
            logging_output.finish(code, "Inventory")
            return code
    except OSError as exc:
        print(f"Cannot open inventory log: {exc}", file=sys.stderr)
        return 2
