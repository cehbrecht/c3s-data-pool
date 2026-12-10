"""Export indexed NetCDF file metadata using the external limscaup-find tool."""

import csv
import logging
import os
import shlex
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


def add_inventory_parser(commands):
    sub = commands.add_parser("inventory", help="export indexed NetCDF metadata with limscaup-find")
    sub.add_argument("--config", type=Path)
    sub.add_argument("--collection", help="collection whose target to query")
    sub.add_argument(
        "--target", type=Path, help="explicit target, overriding the collection target"
    )
    sub.add_argument("--subdir", help="relative subtree, e.g. ScenarioMIP")
    sub.add_argument("--output", required=True, type=Path, help="new local inventory .csv file")
    sub.add_argument("--log-file", type=Path)
    sub.add_argument("--batch", action="store_true", help="default to silent console output")
    verbosity = sub.add_mutually_exclusive_group()
    verbosity.add_argument("--verbose", action="store_true")
    verbosity.add_argument("--silent", action="store_true")


def validate_inventory(filename, target):
    """Check export structure and scope, without stat calls against the data pool."""
    rows = 0
    indexed_bytes = 0
    zero_sizes = 0
    snapshots = set()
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
                relative = path.relative_to(target)
                relative_path(str(relative))
            except ValueError as exc:
                raise ValueError(f"inventory row {rows}: path outside target or invalid") from exc
            if path.suffix != ".nc" or "latest" in relative.parts:
                raise ValueError(f"inventory row {rows}: unexpected file path {path}")
            size = row["size"]
            if not size.isascii() or not size.isdigit():
                raise ValueError(f"inventory row {rows}: size must be a non-negative integer")
            indexed_bytes += int(size)
            zero_sizes += int(size) == 0
            if "mode" in row:
                try:
                    regular = int(row["mode"]) & 0o170000 == 0o100000
                except ValueError as exc:
                    raise ValueError(f"inventory row {rows}: invalid POSIX mode") from exc
                if not regular:
                    raise ValueError(f"inventory row {rows}: expected a regular file")
            if row.get("last_db_update"):
                snapshots.add(row["last_db_update"])
    return rows, indexed_bytes, zero_sizes, snapshots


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
        LOG.info("query_started_utc=%s", datetime.now(timezone.utc).isoformat())
        LOG.info("command=%s", shlex.join(command))
        with Heartbeat("inventory") as heartbeat:
            heartbeat.update("querying LimScaup", target)
            result = subprocess.run(command, capture_output=True, text=True, check=False)
            for label, content in (("stdout", result.stdout), ("stderr", result.stderr)):
                for line in content.splitlines():
                    LOG.info("limscaup %s: %s", label, line)
            if result.returncode:
                LOG.error("limscaup-find failed with exit status %s", result.returncode)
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
        target = inventory_target(args.config, args.collection, args.target)
        if args.subdir is not None:
            target = target / relative_path(args.subdir)
        output = args.output.expanduser().absolute()
        if output.suffix != ".csv":
            raise ValueError("inventory output must be a .csv file")
        if output.exists() or output.is_symlink():
            raise ValueError(f"output already exists: {output}")
        if output.resolve().is_relative_to(target):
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
            if log.is_relative_to(target):
                raise ValueError("log file must be outside the queried data subtree")
        else:
            state = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
            if (state / "c3s-data-pool/logs").resolve().is_relative_to(target):
                raise ValueError("default log directory must be outside the queried data subtree")
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"Cannot configure inventory: {exc}", file=sys.stderr)
        return 2
    verbose = args.verbose or (not args.batch and not args.silent)
    try:
        with RunOutput(
            args.log_file, "inventory", verbose=verbose, silent=not verbose
        ) as logging_output:
            LOG.info("mode=inventory target=%s output=%s", target, output)
            try:
                code = export_inventory(target, output)
            except FileNotFoundError as exc:
                LOG.error("inventory failed: %s; limscaup-find must be available on PATH", exc)
                code = 1
            except (OSError, ValueError, csv.Error) as exc:
                LOG.error("inventory failed: %s", exc)
                code = 1
            except KeyboardInterrupt:
                LOG.error("inventory interrupted; output was not published")
                code = 130
            logging_output.finish(code, "Inventory")
            return code
    except OSError as exc:
        print(f"Cannot open inventory log: {exc}", file=sys.stderr)
        return 2
