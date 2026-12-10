"""Create a CMIP6 Intake candidate catalog from a saved file inventory."""

import csv
import gzip
import logging
import os
import re
import sys
import zlib
from collections import Counter
from http.client import HTTPException
from pathlib import Path
from tempfile import NamedTemporaryFile

from .cache import cache_catalog
from .catalog import catalog_reader, open_catalog, relative_path
from .config import build_catalog_options
from .inventory import inventory_rows
from .output import RunOutput
from .progress import Heartbeat

LOG = logging.getLogger("c3s-data-pool")
FACETS = (
    "activity_id",
    "institution_id",
    "source_id",
    "experiment_id",
    "member_id",
    "table_id",
    "variable_id",
    "grid_label",
    "version",
)
DERIVED = {"ds_id", "path", "size", "mip_era", *FACETS}


def add_build_catalog_parser(commands):
    sub = commands.add_parser(
        "build-catalog", help="create a CMIP6 Intake candidate from an inventory"
    )
    sub.add_argument("--config", type=Path)
    sub.add_argument("--collection")
    sub.add_argument("--target", type=Path, help="root to strip from absolute inventory paths")
    sub.add_argument("--template", help="existing CMIP6 catalog; defaults to collection catalog")
    sub.add_argument("--inventory", required=True, type=Path)
    sub.add_argument(
        "--output", required=True, type=Path, help="new .csv or .csv.gz candidate catalog"
    )
    sub.add_argument("--cache-dir", type=Path)
    sub.add_argument("--refresh-catalog", action="store_true")
    sub.add_argument("--log-file", type=Path)
    sub.add_argument("--batch", action="store_true")
    verbosity = sub.add_mutually_exclusive_group()
    verbosity.add_argument("--verbose", action="store_true")
    verbosity.add_argument("--silent", action="store_true")


def cmip6_facets(value):
    path = relative_path(value)
    if len(path.parts) != 10 or path.suffix != ".nc":
        raise ValueError(f"expected CMIP6 versioned file path: {value}")
    if not re.fullmatch(r"v[0-9]{8}", path.parent.name):
        raise ValueError(f"expected explicit CMIP6 version vYYYYMMDD: {value}")
    return dict(zip(FACETS, path.parts[:-1], strict=True))


def read_template(template):
    """Infer namespace from the template, never substitute CMIP6 for its mip_era."""
    previous = {}
    namespaces = set()
    eras = set()
    with open_catalog(template) as stream:
        reader = catalog_reader(stream, required=tuple(DERIVED))
        columns = list(reader.fieldnames)
        for number, row in enumerate(reader, 1):
            if None in row or any(value is None for value in row.values()):
                raise ValueError(f"template row {number}: malformed CSV row")
            facets = cmip6_facets(row["path"])
            if any(row[key] != value for key, value in facets.items()):
                raise ValueError(f"template row {number}: facets disagree with path")
            suffix = "." + ".".join(Path(row["path"]).parts[:-1])
            if not row["ds_id"].endswith(suffix):
                raise ValueError(f"template row {number}: dataset ID disagrees with path")
            namespace = row["ds_id"][: -len(suffix)]
            if not namespace or not row["mip_era"]:
                raise ValueError(f"template row {number}: empty namespace or mip_era")
            if not row["size"].isascii() or not row["size"].isdigit():
                raise ValueError(f"template row {number}: invalid size")
            namespaces.add(namespace)
            eras.add(row["mip_era"])
            old = previous.get(row["path"])
            if old is not None and old != row:
                raise ValueError(f"template has conflicting duplicate path: {row['path']}")
            previous[row["path"]] = row
    if len(namespaces) != 1 or len(eras) != 1:
        raise ValueError("template must be non-empty with one dataset ID namespace and mip_era")
    return columns, previous, namespaces.pop(), eras.pop()


def build_catalog(inventory, target, template, output, cache_dir=None, refresh=False):
    temporary = None
    counts = Counter(
        files=0,
        datasets=0,
        metadata_reused=0,
        new_files=0,
        changed_files=0,
        unresolved_rows=0,
        zero_sizes=0,
        logical_bytes=0,
    )
    datasets = set()
    seen = set()
    snapshots = set()
    try:
        with Heartbeat("build-catalog") as heartbeat:
            heartbeat.update("loading metadata template", template)
            local = cache_catalog(template, cache_dir, refresh=refresh)
            columns, previous, namespace, era = read_template(local)
            rich_columns = set(columns) - DERIVED
            LOG.info("template columns=%s ds_id_namespace=%s mip_era=%s", columns, namespace, era)
            output.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(
                dir=output.parent, prefix=".c3s-create-", suffix=".part", delete=False
            ) as pending:
                temporary = Path(pending.name)
            opener = gzip.open if output.name.endswith(".gz") else open
            with opener(temporary, "wt", encoding="utf-8", newline="") as destination:
                writer = csv.DictWriter(destination, fieldnames=columns)
                writer.writeheader()
                for entry in inventory_rows(inventory, target):
                    relative = Path(entry["path"]).relative_to(target)
                    path = relative.as_posix()
                    if path in seen:
                        raise ValueError(f"duplicate inventory path: {path}")
                    seen.add(path)
                    facets = cmip6_facets(path)
                    old = previous.get(path)
                    unchanged = old is not None and int(old["size"]) == int(entry["size"])
                    row = dict(old) if unchanged else dict.fromkeys(columns, "")
                    row.update(facets)
                    row.update(
                        path=path,
                        size=entry["size"],
                        mip_era=era,
                        ds_id=namespace + "." + ".".join(relative.parts[:-1]),
                    )
                    counts[
                        "metadata_reused"
                        if unchanged
                        else ("new_files" if old is None else "changed_files")
                    ] += 1
                    if not unchanged and rich_columns:
                        counts["unresolved_rows"] += 1
                        if counts["unresolved_rows"] <= 5:
                            LOG.warning(
                                "metadata unavailable for %s; left blank: %s",
                                path,
                                ", ".join(sorted(rich_columns)),
                            )
                    writer.writerow(row)
                    counts["files"] += 1
                    counts["logical_bytes"] += int(entry["size"])
                    counts["zero_sizes"] += int(entry["size"]) == 0
                    datasets.add(relative.parent)
                    if entry.get("last_db_update"):
                        snapshots.add(entry["last_db_update"])
                    if counts["files"] % 10000 == 0:
                        heartbeat.update("converting inventory", entry["path"], counts["files"])
                        LOG.info("build-catalog progress: files=%s", counts["files"])
            if not counts["files"]:
                raise ValueError("inventory is empty; refusing to publish an empty catalog")
            counts["datasets"] = len(datasets)
            LOG.info("inventory last_db_update=%s", ", ".join(sorted(snapshots)) or "unavailable")
            if counts["unresolved_rows"]:
                LOG.warning(
                    "candidate requires metadata review: unresolved_rows=%s; no time, bbox or level values were guessed",
                    counts["unresolved_rows"],
                )
            if counts["zero_sizes"]:
                LOG.warning(
                    "candidate includes %s zero-byte files; requires review", counts["zero_sizes"]
                )
            with temporary.open("rb") as pending:
                os.fsync(pending.fileno())
            os.link(temporary, output)
            LOG.info("candidate catalog written: %s", output)
            LOG.info(
                "build-catalog summary: %s",
                " ".join(f"{key}={value}" for key, value in counts.items()),
            )
        return 0
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def run_build_catalog(args):
    try:
        target, template = build_catalog_options(
            args.config, args.collection, args.target, args.template
        )
        inventory = args.inventory.expanduser().absolute()
        output = args.output.expanduser().absolute()
        if not output.name.endswith((".csv", ".csv.gz")):
            raise ValueError("output must be .csv or .csv.gz")
        if output.exists() or output.is_symlink():
            raise ValueError(f"output already exists: {output}")
        if output.resolve().is_relative_to(target):
            raise ValueError("output must be outside the data subtree")
        protected = [inventory, output]
        if args.config is not None:
            protected.append(args.config)
        if isinstance(template, Path):
            protected.append(template)
        if output.resolve() in {path.resolve() for path in protected if path != output}:
            raise ValueError("output must differ from inputs")
        if args.log_file is not None:
            log = args.log_file.expanduser().resolve()
            if any(
                log == path.resolve() or (log.exists() and path.exists() and log.samefile(path))
                for path in protected
            ):
                raise ValueError("log must differ from all inputs and output")
            if log.is_relative_to(target):
                raise ValueError("log must be outside the data subtree")
        else:
            state = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
            if (state / "c3s-data-pool/logs").resolve().is_relative_to(target):
                raise ValueError("default log directory must be outside the data subtree")
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"Cannot configure build-catalog: {exc}", file=sys.stderr)
        return 2
    verbose = args.verbose or (not args.batch and not args.silent)
    try:
        with RunOutput(
            args.log_file, "build-catalog", verbose=verbose, silent=not verbose
        ) as output_log:
            LOG.info(
                "mode=build-catalog inventory=%s target=%s template=%s output=%s",
                inventory,
                target,
                template,
                output,
            )
            try:
                code = build_catalog(
                    inventory, target, template, output, args.cache_dir, args.refresh_catalog
                )
            except KeyboardInterrupt:
                LOG.error("catalog creation interrupted; candidate was not published")
                code = 130
            except (
                OSError,
                ValueError,
                RuntimeError,
                EOFError,
                UnicodeError,
                csv.Error,
                zlib.error,
                HTTPException,
            ) as exc:
                LOG.error("catalog creation failed: %s", exc)
                code = 1
            output_log.finish(code, "Create candidate catalog")
            return code
    except OSError as exc:
        print(f"Cannot open log file: {exc}", file=sys.stderr)
        return 2
