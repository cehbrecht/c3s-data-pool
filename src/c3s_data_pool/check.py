"""Verify a reproducible sample of catalog SHA-256 values against the target pool."""

import csv
import hashlib
import logging
import math
import os
import re
import stat
import sys
import zlib
from http.client import HTTPException
from pathlib import Path

from .cache import cache_catalog
from .catalog import catalog_entry, catalog_reader, open_catalog
from .config import check_options
from .output import RunOutput
from .progress import Heartbeat

LOG = logging.getLogger("c3s-data-pool")


def add_check_parser(commands):
    sub = commands.add_parser("check", help="check sampled target files against catalog SHA-256")
    sub.add_argument("--config", type=Path)
    sub.add_argument("--collection")
    sub.add_argument("--target", type=Path)
    sub.add_argument("--catalog", help="local CSV or HTTPS .csv.gz with path, size, sha256")
    sub.add_argument("--cache-dir", type=Path)
    sub.add_argument("--refresh-catalog", action="store_true")
    sample = sub.add_mutually_exclusive_group()
    sample.add_argument(
        "--sample-rate",
        type=float,
        default=0.05,
        help="fraction (default %(default)s, full scan 1)",
    )
    sample.add_argument("--sample-size", type=int, help="check up to N files")
    sub.add_argument("--seed", default="c3s-cmip6", help="change the reproducible sample")
    sub.add_argument("--dry-run", action="store_true", help="plan without opening target files")
    sub.add_argument("--log-file", type=Path)
    sub.add_argument("--batch", "--silent", action="store_true", help="log to file only")


def select_sample(filename, seed, rate, count):
    # Rank by path so row order is irrelevant and larger samples include smaller ones.
    entries = {}
    with open_catalog(filename) as stream:
        for row in catalog_reader(stream, required=("path", "size", "sha256")):
            _, size = catalog_entry(row)
            path = row["path"]
            if path in entries:
                raise ValueError(f"duplicate catalog path: {path}")
            if not re.fullmatch("[0-9a-fA-F]{64}", row["sha256"]):
                raise ValueError(f"missing or invalid sha256: {path}")
            entries[path] = (size, row["sha256"].lower())
    if not entries:
        raise ValueError("empty catalog")
    limit = count or math.ceil(rate * len(entries))
    paths = sorted(entries, key=lambda p: hashlib.sha256(f"{seed}\0{p}".encode()).digest())
    return len(entries), [(p, *entries[p]) for p in paths[:limit]]


def check_file(root, path, size, expected):
    file = root / path
    if not file.parent.resolve(strict=True).is_relative_to(root):
        raise ValueError("parent outside target")
    info = file.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("expected regular file")
    if info.st_size != size:
        raise ValueError(f"size mismatch expected={size} actual={info.st_size}")
    with open(
        file, "rb", opener=lambda name, flags: os.open(name, flags | os.O_NOFOLLOW)
    ) as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    if actual != expected:
        raise ValueError(f"sha256 mismatch expected={expected} actual={actual}")


def check(args, target, catalog):
    with Heartbeat("check") as heartbeat:
        heartbeat.update("selecting sample", catalog)
        local = cache_catalog(catalog, args.cache_dir, refresh=args.refresh_catalog)
        total, sample = select_sample(local, args.seed, args.sample_rate, args.sample_size)
        LOG.info(
            "catalog=%s target=%s seed=%s rows=%d selected=%d planned_bytes=%d dry_run=%s",
            catalog,
            target,
            args.seed,
            total,
            len(sample),
            sum(s for _, s, _ in sample),
            args.dry_run,
        )
        if args.dry_run:
            return 0
        root = target.resolve(strict=True)
        failed = 0
        for i, (path, size, expected) in enumerate(sample):
            heartbeat.update("checking sha256", path, i, len(sample))
            try:
                check_file(root, path, size, expected)
                LOG.info("OK %s", path)
            except (OSError, ValueError, RuntimeError) as exc:
                failed += 1
                LOG.error("FAILED %s: %s", path, exc)
        LOG.info(
            "check summary: checked=%d passed=%d failed=%d",
            len(sample),
            len(sample) - failed,
            failed,
        )
        return int(bool(failed))


def run_check(args):
    try:
        if not 0 < args.sample_rate <= 1 or (
            args.sample_size is not None and args.sample_size <= 0
        ):
            raise ValueError("sample rate must be in (0, 1] and sample size must be positive")
        target, catalog = check_options(args.config, args.collection, args.target, args.catalog)
        if args.log_file:
            log = args.log_file.expanduser().resolve()
            if log.is_relative_to(target.resolve()) or any(
                log == p.resolve() or (log.exists() and p.exists() and log.samefile(p))
                for p in (args.config, catalog)
                if isinstance(p, Path)
            ):
                raise ValueError("log must be outside the target and distinct from inputs")
        with RunOutput(args.log_file, "check", verbose=not args.batch, silent=args.batch) as output:
            try:
                code = check(args, target, catalog)
            except (
                OSError,
                ValueError,
                RuntimeError,
                EOFError,
                csv.Error,
                zlib.error,
                HTTPException,
            ) as exc:
                LOG.error("check failed: %s", exc)
                code = 1
            except KeyboardInterrupt:
                LOG.error("check interrupted")
                code = 130
            output.finish(code, "Checksum check")
            return code
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"Cannot configure check: {exc}", file=sys.stderr)
        return 2
