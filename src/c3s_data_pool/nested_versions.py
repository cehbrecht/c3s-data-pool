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
    sub.add_argument(
        "--check-outer",
        action="store_true",
        help="check whether each outer directory contains only the matching version directory",
    )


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


def check_outer(fd, path):
    """Stop at the first sibling. A missing or replaced duplicate is inconclusive."""
    found = False
    with os.scandir(fd) as entries:
        for entry in entries:
            if entry.name != path.name:
                LOG.info("outer has other entries (live) %s example=%r", path.parent, entry.name)
                return "other_entries"
            found = entry.is_dir(follow_symlinks=False)
    if not found:
        raise OSError("matching version directory missing or replaced")
    LOG.info("outer contains only duplicate (live) %s", path.parent)
    return "only_duplicate"


def inner_empty(parent_fd, name):
    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
    try:
        with os.scandir(fd) as entries:
            return next(entries, None) is None
    finally:
        os.close(fd)


def report_versions(target, heartbeat, *, check_parents=False):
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
    outer = dict(only_duplicate=0, other_entries=0, unknown=0)
    for i, path in enumerate(sorted(candidates)):
        indexed = path in populated
        if indexed:
            LOG.info("non-empty (index) %s", path)
            if not check_parents:
                continue
        heartbeat.update("checking version directories", path, i, len(candidates))
        try:
            # Reuse the anchored outer directory for both checks.
            with open_root(path.parent) as fd:
                if check_parents:
                    try:
                        outer[check_outer(fd, path)] += 1
                    except OSError as exc:
                        outer["unknown"] += 1
                        LOG.error("outer unknown %s: %s", path.parent, exc)
                if indexed:
                    continue
                try:
                    if inner_empty(fd, path.name):
                        empty += 1
                        LOG.info("empty (live) %s", path)
                    else:
                        live_populated += 1
                        LOG.info("non-empty (live) %s", path)
                except OSError as exc:
                    errors += 1
                    LOG.error("unknown %s: %s", path, exc)
        except OSError as exc:
            if check_parents:
                outer["unknown"] += 1
                LOG.error("outer unknown %s: %s", path.parent, exc)
            if not indexed:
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
    if check_parents:
        LOG.info(
            "outer-versions summary: candidates=%d only_duplicate=%d other_entries=%d unknown=%d",
            len(candidates),
            outer["only_duplicate"],
            outer["other_entries"],
            outer["unknown"],
        )
    return 1 if errors or outer["unknown"] else 0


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
                    code = report_versions(target, heartbeat, check_parents=args.check_outer)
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
