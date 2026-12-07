"""Remove explicitly selected transfer artifacts without following symlinks."""

import logging
import os
import shutil
import sys
from contextlib import contextmanager
from pathlib import Path

from .catalog import relative_path
from .config import clean_options
from .output import RunOutput
from .progress import Heartbeat

LOG = logging.getLogger("c3s-data-pool")


def add_clean_parser(commands):
    sub = commands.add_parser(
        "clean", help="remove latest directories/symlinks and *.paths.txt transfer artifacts"
    )
    sub.add_argument("--config", type=Path, help="TOML cleanup rules and collection targets")
    sub.add_argument("--collection", help="collection whose target to clean (requires --config)")
    sub.add_argument(
        "--target", type=Path, help="explicit target, overriding the collection target"
    )
    sub.add_argument("--subdir", help="relative subtree within the target, e.g. ScenarioMIP")
    mode = sub.add_mutually_exclusive_group()
    mode.add_argument(
        "--apply", action="store_true", help="delete matching entries after confirmation"
    )
    mode.add_argument("--dry-run", action="store_true", help="list matches only (default)")
    sub.add_argument("--batch", action="store_true", help="skip confirmation; default to silent")
    verbosity = sub.add_mutually_exclusive_group()
    verbosity.add_argument("--verbose", action="store_true")
    verbosity.add_argument("--silent", action="store_true")
    sub.add_argument("--log-file", type=Path)


@contextmanager
def open_root(target):
    """Open every root component without following symlinks; retain an anchored fd."""
    if target == Path(target.anchor):
        raise ValueError("cannot clean a filesystem root")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(target.anchor, flags)
    try:
        for component in target.parts[1:]:
            if component in {".", ".."}:
                raise ValueError("target must not contain traversal components")
            child = os.open(component, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def clean_tree(
    root_fd, target, *, apply=False, directory_names=("latest",), file_suffixes=(".paths.txt",)
):
    """Walk using directory fds, including during deletion to avoid symlink traversal."""
    counts = dict(scanned=0, matched=0, removed=0, errors=0)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW

    def walk(fd, directory, heartbeat):
        try:
            with os.scandir(fd) as entries:
                for entry in entries:
                    path = directory / entry.name
                    heartbeat.update("cleaning" if apply else "scanning", path, counts["scanned"])
                    counts["scanned"] += 1
                    try:
                        is_link = entry.is_symlink()
                        is_dir = entry.is_dir(follow_symlinks=False)
                        latest = entry.name in directory_names and (is_link or is_dir)
                        manifest = entry.name.endswith(tuple(file_suffixes)) and (
                            is_link or entry.is_file(follow_symlinks=False)
                        )
                        if latest or manifest:
                            counts["matched"] += 1
                            LOG.info("%s %s", "removing" if apply else "would remove", path)
                            if apply:
                                if is_dir:
                                    if not shutil.rmtree.avoids_symlink_attacks:
                                        raise OSError(
                                            "safe directory removal unavailable on this platform"
                                        )
                                    shutil.rmtree(entry.name, dir_fd=fd)
                                else:
                                    os.unlink(entry.name, dir_fd=fd)
                                counts["removed"] += 1
                        elif is_dir:
                            child = os.open(entry.name, flags, dir_fd=fd)
                            try:
                                walk(child, path, heartbeat)
                            finally:
                                os.close(child)
                    except OSError as exc:
                        counts["errors"] += 1
                        LOG.error("clean failed %s: %s", path, exc)
        except OSError as exc:
            counts["errors"] += 1
            LOG.error("cannot scan %s: %s", directory, exc)

    with Heartbeat("clean") as heartbeat:
        walk(root_fd, target, heartbeat)
    LOG.info("clean summary: %s", " ".join(f"{key}={value}" for key, value in counts.items()))
    return 1 if counts["errors"] else 0


def run_clean(args):
    try:
        target, rules = clean_options(args.config, args.collection, args.target)
        if args.subdir is not None:
            target = target / relative_path(args.subdir)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"Cannot configure clean: {exc}", file=sys.stderr)
        return 2
    # Keep logs outside the data subtree, including for a read-only dry-run.
    log_location = (
        args.log_file.expanduser()
        if args.log_file is not None
        else Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
        / "c3s-data-pool/logs"
    )
    verbose = args.verbose or (not args.batch and not args.silent)
    try:
        if log_location.resolve().is_relative_to(target.resolve()):
            raise ValueError("clean log must be outside the target subtree")
        with open_root(target) as fd:
            with RunOutput(args.log_file, "clean", verbose=verbose, silent=not verbose) as output:
                LOG.info(
                    "mode=%s target=%s", "clean-apply" if args.apply else "clean-dry-run", target
                )
                LOG.info("clean rules: %s", rules)
                code = 0
                try:
                    if args.apply and not args.batch:
                        print(
                            f"Delete directory names {rules['directory_names']} "
                            f"(including directory contents) and file suffixes "
                            f"{rules['file_suffixes']} under {target}? [y/N]: ",
                            end="",
                            file=sys.stderr,
                            flush=True,
                        )
                        try:
                            confirmed = input().strip().lower() in {"y", "yes"}
                        except (EOFError, OSError):
                            confirmed = False
                        if not confirmed:
                            LOG.info("clean cancelled; no entries removed")
                            code = 1
                    if code == 0:
                        code = clean_tree(fd, target, apply=args.apply, **rules)
                except KeyboardInterrupt:
                    LOG.error("clean interrupted; completed removals cannot be undone")
                    code = 130
                output.finish(code, "Clean apply" if args.apply else "Clean dry-run")
                return code
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"Cannot clean target: {exc}", file=sys.stderr)
        return 2
