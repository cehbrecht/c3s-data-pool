"""Report duplicate version directories without walking the collection."""

import csv
import logging
import os
import re
import stat
import sys
from collections import defaultdict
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


def add_repair_parser(commands):
    sub = commands.add_parser(
        "repair",
        aliases=["nested-versions"],
        help="inspect duplicate version directories and plan repairs (read-only)",
        description=(
            "Find repeated version directories such as v20191122/v20191122. "
            "Check empty branches and optionally save a review CSV. "
            "No data directories are changed."
        ),
    )
    add_query_options(sub)
    sub.add_argument(
        "--check-outer",
        action="store_true",
        help="check whether each outer directory contains only the matching version directory",
    )

    sub.add_argument(
        "--check-ancestors",
        action="store_true",
        help="include outer checks and trace empty branches up to the CMIP6 variable",
    )
    sub.add_argument(
        "--plan",
        type=Path,
        metavar="CSV",
        help="save a new bottom-up review CSV outside the target (implies --check-ancestors)",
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


def check_level(level, children, target, heartbeat):
    """Group shared parents and stop at the first entry outside the empty branches."""
    groups = defaultdict(set)
    for child in children:
        parent = child.parent
        if parent == target or not parent.is_relative_to(target):
            LOG.info("stop at scope boundary %s", target)
            continue
        if level == "grid" and not re.fullmatch(r"g[nrm][a-z0-9]*", parent.name):
            LOG.warning("stop at unrecognized grid %s", parent)
            continue
        groups[parent].add(child.name)

    eligible = set()
    errors = 0
    for i, (parent, expected) in enumerate(sorted(groups.items())):
        heartbeat.update(f"checking {level} directories", parent, i, len(groups))
        try:
            with open_root(parent) as fd, os.scandir(fd) as entries:
                for entry in entries:
                    if entry.name not in expected:
                        LOG.info("%s has other entries %s example=%r", level, parent, entry.name)
                        break
                    if not entry.is_dir(follow_symlinks=False):
                        raise OSError(f"expected directory replaced: {entry.name}")
                    expected.remove(entry.name)
                else:
                    if expected:
                        raise OSError(f"missing expected children: {sorted(expected)}")
                    eligible.add(parent)
                    LOG.info("%s contains only affected branches %s", level, parent)
        except OSError as exc:
            errors += 1
            LOG.error("%s unknown %s: %s", level, parent, exc)
    LOG.info(
        "%s summary: checked=%d only_affected=%d other_entries=%d unknown=%d",
        level,
        len(groups),
        len(eligible),
        len(groups) - len(eligible) - errors,
        errors,
    )
    return eligible, errors


def save_plan(filename, levels):
    """Publish a complete review list without replacing an earlier report."""
    filename.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".nested-versions-", dir=filename.parent) as directory:
        temporary = Path(directory) / "plan.csv"
        with temporary.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.writer(stream)
            writer.writerow(["level", "path", "condition"])
            for level, paths in levels.items():
                for path in sorted(paths):
                    writer.writerow(
                        [level, path, "empty" if level == "inner" else "after_children"]
                    )
        os.link(temporary, filename)
    LOG.info("review plan saved to %s", filename)


def report_versions(target, heartbeat, *, check_parents=False, ancestors=False, plan=None):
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

    ancestors = ancestors or plan is not None
    check_parents = check_parents or ancestors
    empty = set()
    only_duplicate = set()
    live_populated = errors = 0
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
                        status = check_outer(fd, path)
                        outer[status] += 1
                        if status == "only_duplicate":
                            only_duplicate.add(path)
                    except OSError as exc:
                        outer["unknown"] += 1
                        LOG.error("outer unknown %s: %s", path.parent, exc)
                if indexed:
                    continue
                try:
                    if inner_empty(fd, path.name):
                        empty.add(path)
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
        len(empty),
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
    errors += outer["unknown"]
    if ancestors:
        eligible_outer = {p.parent for p in empty & only_duplicate if p.parent != target}
        grids, grid_errors = check_level("grid", eligible_outer, target, heartbeat)
        variables, variable_errors = check_level("variable", grids, target, heartbeat)
        errors += grid_errors + variable_errors
        levels = dict(inner=empty, outer=eligible_outer, grid=grids, variable=variables)
        LOG.info(
            "review summary: inner=%d outer=%d grid=%d variable=%d total=%d",
            len(empty),
            len(eligible_outer),
            len(grids),
            len(variables),
            sum(map(len, levels.values())),
        )
        if plan and not errors:
            save_plan(plan, levels)
        elif plan:
            LOG.error("incomplete checks: review plan not saved")
    return 1 if errors else 0


def run_repair(args):
    try:
        target = inventory_target(args.config, args.collection, args.target, command=args.command)
        root = target
        if args.subdir is not None:
            target = inventory_target(
                target=target / relative_path(args.subdir), command=args.command
            )
        state = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
        log = (args.log_file or state / "c3s-data-pool/logs").expanduser().resolve()
        plan = args.plan.expanduser().absolute() if args.plan else None
        if plan:
            if plan.suffix != ".csv" or plan.exists() or plan.is_symlink():
                raise ValueError("--plan requires a new .csv file")
            if plan.resolve().is_relative_to(root.resolve()) or plan.resolve() == log:
                raise ValueError("plan must be outside the target and differ from the log")
        if log.is_relative_to(root.resolve()):
            raise ValueError("log must be outside the queried subtree")
        if args.config and (
            log == args.config.resolve() or (log.exists() and log.samefile(args.config))
        ):
            raise ValueError("log must differ from config")
        verbose = args.verbose or (not args.batch and not args.silent)
        with RunOutput(args.log_file, args.command, verbose=verbose, silent=not verbose) as output:
            LOG.info("mode=%s target=%s", args.command, target)
            try:
                with Heartbeat(args.command) as heartbeat:
                    code = report_versions(
                        target,
                        heartbeat,
                        check_parents=args.check_outer,
                        ancestors=args.check_ancestors,
                        plan=plan,
                    )
            except (OSError, ValueError, csv.Error) as exc:
                LOG.error("%s failed: %s", args.command, exc)
                code = 1
            except KeyboardInterrupt:
                LOG.error("%s interrupted", args.command)
                code = 130
            output.finish(code, "Nested version report")
            return code
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"Cannot configure {args.command}: {exc}", file=sys.stderr)
        return 2
