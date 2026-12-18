"""Report duplicate version directories without walking the collection."""

import csv
import logging
import os
import re
import stat
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from .catalog import relative_path
from .clean import open_root
from .config import inventory_target
from .inventory import add_query_options, run_find
from .output import RunOutput
from .progress import Heartbeat

LOG = logging.getLogger("c3s-data-pool")
VERSION = r"v[0-9]{8}"


def add_nested_versions_parser(commands):
    sub = commands.add_parser(
        "nested-versions", help="report repeated version directories and check apparent empties"
    )
    add_query_options(sub)


def duplicate(path):
    return path.name == path.parent.name and re.fullmatch(VERSION, path.name)


def indexed_versions(filename, target):
    """Collect directory rows and direct child evidence in either order."""
    candidates = set()
    populated = set()
    snapshots = set()
    with filename.open(newline="", encoding="utf-8-sig") as stream:
        reader = csv.DictReader(stream, strict=True)
        fields = reader.fieldnames or []
        if not {"path", "mode"}.issubset(fields) or len(set(fields)) != len(fields):
            raise ValueError("expected unique LimScaup columns including path and mode")
        for row in reader:
            if None in row or None in row.values():
                raise ValueError(f"malformed LimScaup row {reader.line_num}")
            path = Path(row["path"])
            relative = relative_path(str(path.relative_to(target)))
            mode = int(row["mode"])
            if row.get("last_db_update"):
                snapshots.add(row["last_db_update"])
            if "latest" in relative.parent.parts:
                continue
            if duplicate(path) and stat.S_ISDIR(mode):
                candidates.add(path)
            if path.parent != target and duplicate(path.parent):
                populated.add(path.parent)
    LOG.info("last_db_update=%s", ", ".join(sorted(snapshots)) or "not supplied in CSV")
    return candidates | populated, populated


def report_versions(target, heartbeat):
    with TemporaryDirectory(prefix="c3s-nested-versions-") as directory:
        export = Path(directory) / "versions.csv"
        # Include every entry type directly under a pair, even hidden files and links.
        predicate = f"regexp_matches(path, '/{VERSION}/{VERSION}(/[^/]+)?/?$')"
        command = [
            "limscaup-find",
            f"{target}/*",
            "--add",
            "mode",
            "--filter",
            predicate,
            "--save",
            str(export),
        ]
        heartbeat.update("querying LimScaup", target)
        if run_find(command):
            return 1
        candidates, populated = indexed_versions(export, target)

    empty = live_populated = errors = 0
    for i, path in enumerate(sorted(candidates)):
        if path in populated:
            LOG.info("non-empty (index) %s", path)
            continue
        heartbeat.update("checking apparent empties", path, i, len(candidates))
        try:
            with open_root(path) as fd, os.scandir(fd) as entries:
                if next(entries, None) is None:
                    empty += 1
                    LOG.info("empty (live) %s", path)
                else:
                    live_populated += 1
                    LOG.info("non-empty (live) %s", path)
        except OSError as exc:
            errors += 1
            LOG.error("unknown %s: %s", path, exc)
    LOG.info(
        "nested-versions summary: candidates=%d empty=%d non_empty=%d unknown=%d "
        "indexed_non_empty=%d live_checks=%d",
        len(candidates),
        empty,
        len(populated) + live_populated,
        errors,
        len(populated),
        len(candidates) - len(populated),
    )
    return 1 if errors else 0


def run_nested_versions(args):
    try:
        target = inventory_target(
            args.config, args.collection, args.target, command="nested-versions"
        )
        if args.subdir is not None:
            target = inventory_target(
                target=target / relative_path(args.subdir), command="nested-versions"
            )
        state = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
        log = (args.log_file or state / "c3s-data-pool/logs").expanduser().resolve()
        if log.is_relative_to(target.resolve()):
            raise ValueError("log must be outside the queried subtree")
        if args.config and (
            log == args.config.resolve() or (log.exists() and log.samefile(args.config))
        ):
            raise ValueError("log must differ from config")
        verbose = args.verbose or (not args.batch and not args.silent)
        with RunOutput(
            args.log_file, "nested-versions", verbose=verbose, silent=not verbose
        ) as output:
            LOG.info("mode=nested-versions target=%s", target)
            try:
                with Heartbeat("nested-versions") as heartbeat:
                    code = report_versions(target, heartbeat)
            except (OSError, ValueError, csv.Error) as exc:
                LOG.error("nested-versions failed: %s", exc)
                code = 1
            except KeyboardInterrupt:
                LOG.error("nested-versions interrupted")
                code = 130
            output.finish(code, "Nested version report")
            return code
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"Cannot configure nested-versions: {exc}", file=sys.stderr)
        return 2
