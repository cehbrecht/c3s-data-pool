# c3s-data-pool

Build and verify catalog-selected data pools using hardlinks or independent
copies. Designed for C3S migrations; works with any catalog using the same schema.

## Install

Requires Conda and Python 3.12 or newer:

```sh
make env
make install
conda activate ./.conda-env
```

The Conda environment is defined in [environment.yml](environment.yml); package
and development dependencies are in [pyproject.toml](pyproject.toml).
Make uses `.conda-env/bin/python` directly, so activation is optional.

## Configure

Edit [config/dkrz.toml](config/dkrz.toml). Each collection defines:

- `catalog`: HTTPS `.csv.gz` URL or local `.csv` / `.csv.gz` file.
- `source`: existing data pool root.
- `target`: retained pool root, outside the source cleanup scope.

For catalog updates, `source_catalog` identifies the original input and `mip_era`
provides the value to add. The existing `catalog` field is the new local output
used by subsequent builds and verification.

Catalog rows require `path`, `size` (bytes) and `mip_era`. Paths are relative to
source/target roots and include dataset versions. Local config paths are relative
to the config directory. Adjust data roots to match your host's mounts.

Check versions in the [main Intake catalog](https://raw.githubusercontent.com/cp4cds/c3s_34g_manifests/refs/heads/master/intake/catalogs/c3s.yaml).
For migrations, use fixed local snapshots or URLs pinned to a Git commit.
Remote catalogs are cached locally and streamed row by row.

## Check a sample against catalog SHA-256 values

`check` reads the catalog's `path`, `size` and `sha256` columns. The DKRZ CMIP6
`check_catalog` pins the December 19, 2026 update-branch snapshot. Other commands
still use `catalog`. Override either default for this run with `--catalog` (local
CSV, gzip CSV or HTTPS gzip CSV). Without config, supply `--target` and `--catalog`.

```sh
# Preview the sample and byte count without opening data files.
c3s-data-pool check --config config/dkrz.toml --collection c3s-cmip6 --dry-run

# Submit from the repository root on Levante, replacing ACCOUNT.
sbatch --account=ACCOUNT scripts/levante-check.sbatch
tail -F logs/c3s-check-JOB_ID.log
```

By default the command checks 5% of files, rounded up. The December snapshot
selects 18,093 of 361,850 files (2.78 TB). Pass `--sample-rate 0.01` for 1%,
`--sample-size 10` for up to ten files, or `--sample-rate 1` for every file.
These options also work on the batch script. A larger run with the same seed
rechecks the smaller sample. Change `--seed` for a different selection.
The batch script requests one CPU and 24 hours by default.

The command validates every catalog row before opening sampled files. Missing
or malformed digests and duplicate paths fail the run. Each selected file is
checked for type and size before hashing. The log lists successes and failures.
Any failure gives a nonzero exit code. A successful sample only verifies the
selected files. The existing `verify` command still checks types and sizes.

## Report pool sizes on Levante

Run from the repository root with [LimScaup](https://docs.dkrz.de/doc/levante/limscaup.html)
on PATH. The report queries each directory in `[report.pools]` once, in config order.
These are the active pool roots, independent of build and verification targets.

```sh
.conda-env/bin/c3s-data-pool report --config config/dkrz.toml
.conda-env/bin/c3s-data-pool report --config config/dkrz.toml --format json > pools.json
```

Text (default) shows decimal TB, indexed path counts and the database timestamp
for each pool. JSON includes exact byte counts and the UTC report generation time.
Snapshots can lag recent transfers. Path counts include directories, and totals
can count hardlinked data more than once. If a query fails or its summary cannot
be read, the command exits nonzero and writes diagnostics to stderr without
printing an incomplete total.

## Export a file inventory

To export the indexed NetCDF files currently in a retained pool, run on Levante:

```sh
c3s-data-pool inventory --config config/dkrz.toml --collection c3s-cmip6 \
  --output catalogs/c3s-cmip6-inventory-20261210.csv
```

This calls `limscaup-find` on the collection **target**, without walking Lustre or
reading data files. Add `--subdir ScenarioMIP` to restrict the query, or use
`--target PATH` without a config. It selects regular `.nc` files outside `latest`
directories and preserves the raw CSV columns, including indexed sizes. Output
must be a new `.csv` outside the queried subtree; no `--apply` is required because
only a metadata export is written. Failures do not publish partial output.

The timestamped log records the command, tool output, row count and snapshot dates
when supplied in the CSV. Missing snapshot dates are reported as unavailable, not
replaced with the query date. LimScaup's index can be stale and its sizes may be
block-based; this export is **not yet an Intake catalog or live size verification**.
Compare some sizes with `stat` before using them as exact byte counts. See the
[DKRZ documentation](https://docs.dkrz.de/doc/levante/limscaup.html).
No Slurm job is needed for this metadata-index query. `limscaup-find` must be on
`PATH`; it is not installed by this Python package. `--log-file`, `--verbose`,
`--silent` and `--batch` are supported.

Compare a sample from an existing inventory with live file types and exact sizes:

```sh
c3s-data-pool inventory --verify catalogs/c3s-cmip6-inventory-20261210.csv
# Optionally change the number of checks:
c3s-data-pool inventory --verify catalogs/c3s-cmip6-inventory-20261210.csv --sample-size 20
```

Verification reads the CSV locally and selects a reproducible sample spread across
its rows (default: 10, or all rows if fewer). Only sampled data paths receive a
`stat` call; no contents are read and LimScaup is not invoked. Missing files, type
errors and size mismatches are logged, and cause a non-zero exit status. An empty
inventory also fails. The input is never modified. Config is optional; supplying
`--config`/`--collection` or `--target` additionally validates inventory path scope.
A matching sample is not verification of the full pool, file contents or index freshness.

## Update an existing catalog

To create a new CMIP6 candidate from an inventory instead of updating an existing
file list:

```sh
c3s-data-pool build-catalog --config config/dkrz.toml --collection c3s-cmip6 \
  --inventory catalogs/c3s-cmip6-inventory-20261210.csv \
  --output catalogs/c3s-cmip6_v20261210.csv.gz
```

The configured catalog supplies the schema and reusable metadata. No data-pool
access or Slurm job is needed. New files get path-derived CMIP6 facets and indexed
sizes; unavailable rich metadata stays blank and is reported for review. See
[catalog creation details](docs/build-catalog.md). This does not change the config
or publish a release.

Add or refresh `size` from actual source-file metadata and set `mip_era`, preserving
the existing paths, row order and other columns. CMIP5 and CORDEX already use
published `_v2` catalogs and need no update. For another catalog or revision,
create an update config using the [documented example](docs/catalog-update.md):

```sh
c3s-data-pool update-catalog \
  --config config/catalog-update.toml --collection c3s-cordex --progress
```

Explicit `--catalog`, `--source`, `--output` and `--mip-era` options are also
supported, with or without config defaults. Input may be an HTTPS `.csv.gz` URL.
A new output path is required;
the input is never modified. No output is published if any file or row fails.
See [catalog update details](docs/catalog-update.md), including running on Slurm.

## Build and verify

```sh
# Dry-run: check source existence, regular-file type and actual size.
c3s-data-pool build --config config/dkrz.toml

# Create hardlinks after confirming the displayed roots.
c3s-data-pool build --config config/dkrz.toml --apply

# Alternatively, create independent copies (requires additional storage).
c3s-data-pool build --config config/dkrz.toml --copy --apply

# Verify retained files without requiring the original source.
c3s-data-pool verify --config config/dkrz.toml
```

Add `--collection NAME` to select a collection; repeat it to select several.
Hardlink is the default; `--hardlink` makes it explicit. Both build methods
continue after file errors, preserve completed files and return non-zero if
anything failed. Existing data files are never overwritten, modified or deleted.

Console output is verbose by default. Use `--progress` for an interactive progress
bar or `--silent` for no console progress/status. `--batch` skips confirmation and
defaults to silent; writes still require `--apply`. Explicit console options
override defaults. All modes keep detailed timestamped file logs, including
heartbeats during slow filesystem calls. Use `--log-file PATH` to choose the log.

See [catalog and file-handling details](docs/behavior.md) for caching, counters,
copy publication and error behavior. For unattended jobs, see
[Slurm batch instructions for Levante](docs/levante.md).

## Migration

1. Review roots and catalog versions, then run a dry-run. Dry-run does not check
   destination conflicts or write permissions.
2. Build with `--apply`, then verify against the same catalogs. Require exit `0`.
3. Switch CDS/Rook or other consumers to the retained roots and check access.
4. Coordinate removal of original paths only after these checks.

Hardlinks require the same filesystem and sufficient permissions. They survive
removal of original paths, but in-place changes affect all links. Copies are
independent. Verification checks types and sizes, not checksums.
There is no pruning or synchronization; files absent from a catalog remain.

## Plan repairs for duplicate version directories on Levante

Run `repair` against the configured collection target. It only inspects the data
and writes reports. The previous command name `nested-versions` remains an alias
with the same options and summary fields.

```sh
.conda-env/bin/c3s-data-pool repair --config config/dkrz.toml --collection c3s-cmip6 \
  --log-file nested-versions.log
```

Add `--subdir ScenarioMIP` to narrow the search, or use `--target PATH` for an
explicit root. The command logs each inner directory whose name repeats its
parent's exact eight-digit version, such as `tas/gn/v20191122/v20191122`.
It skips paths under `latest` and never follows symlinks during live checks.

One `limscaup-find` query retrieves version pairs and their immediate children.
Any indexed child counts as **non-empty (index)**. For the remaining candidates,
the command reads at most the first entry on Lustre, including hidden files,
subdirectories and broken links. It reports **empty (live)** or **non-empty
(live)**. Missing or inaccessible candidates are **unknown** and cause a
nonzero exit. A failed query never triggers a recursive scan.

The summary gives distinct candidate, empty, non-empty and unknown counts,
plus the number of indexed positives and live checks. Check `last_db_update`
when interpreting the results. Recent directories can be absent from the index,
and indexed positives are not rechecked. There is no deletion mode.

Add `--check-outer` to check whether the outer versions contain anything else:

```sh
.conda-env/bin/c3s-data-pool repair --config config/dkrz.toml --collection c3s-cmip6 \
  --check-outer --log-file nested-versions-outer.log
```

The same index query identifies the pairs. For each pair, the command also
reads the outer directory on Lustre, stopping at the first sibling. The
`outer-versions` summary counts directories containing only the matching
directory (`only_duplicate`), those with siblings (`other_entries`), and
inconclusive checks (`unknown`). The log gives one example sibling when found.
Hidden entries and symlinks count. Check the inner summary separately to
see whether the matching directories themselves are empty.

### Trace empty branches for later review

Use `--check-ancestors` for a log-only report. To also save a new CSV, use
`--plan`, which implies both ancestor and outer checks:

```sh
.conda-env/bin/c3s-data-pool repair --config config/dkrz.toml --collection c3s-cmip6 \
  --plan nested-versions-review.csv --log-file nested-versions-review.log
```

Starting with live-confirmed empty duplicates, the report works up through
the outer version, grid and variable. It assumes the CMIP6 layout
`table/variable/grid/version/version` and stops before the table or the
selected root (including `--subdir`). Only grid names matching
`g[nrm][a-z0-9]*` are considered. Each affected grid or variable is checked
once, even when several empty branches share it. The first unrelated entry
stops that branch and is logged. No unrelated subtree is walked.

The CSV lists distinct absolute paths in child-first order. The `condition`
column distinguishes directories observed `empty` from parents that would
be empty only `after_children`. The latter must contain exactly the listed
child directories. The CSV must be outside the collection target. Existing
files are preserved and incomplete checks prevent publication.
This is a snapshot for review. Any future cleanup must recheck the live
directories. The command has no deletion mode.

## Clean transfer artifacts

After synchronization, preview removal of directories/symlinks named exactly
`latest` and regular files/symlinks ending in `.paths.txt` within an explicit subtree:

```sh
c3s-data-pool clean --target /work/ik1017/C3SCMIP6/data/c3s-cmip6/ScenarioMIP
# Delete after confirmation; add --batch for unattended use.
c3s-data-pool clean --target /work/ik1017/C3SCMIP6/data/c3s-cmip6/ScenarioMIP --apply
```

Dry-run is the default, including with `--batch`. Symlinks are never followed;
actual `latest` directories are removed with their contents. Other versioned data
is retained. The target and its ancestors must not be symlinks. No catalog or config
is required. Errors are logged and scanning continues, with a non-zero exit status
on failure. Use `--log-file` outside the target subtree; verbose/silent and batch
defaults match the other commands. Cleanup is explicit and is never part of a build.

Rules can be configured globally in TOML:

```toml
[clean]
directory_names = ["latest"]
file_suffixes = [".paths.txt"]
```

These are literal matches, not glob patterns. A `[collections.NAME.clean]` table
can override either list for that collection; an empty list disables that category.
Omitted lists use the defaults above. Select a collection target and optionally
limit it to a relative subtree (no catalog is read):

```sh
c3s-data-pool clean --config config/dkrz.toml --collection c3s-cmip6 --subdir ScenarioMIP
# Add --apply to delete after confirmation.
```

An explicit `--target` overrides the configured target and also works with
`--config` alone to use the global rules.

## Develop

```sh
make develop             # Update Conda, then install the editable package and dev tools
make update              # Update only the Conda environment
make check               # Lint, formatting checks and all tests
make format              # Format Python code
make test-integration    # Synthetic CMIP6 and decadal pool tests
```

After pulling changes, run `make develop` to refresh both the environment and
the editable installation. With an external interpreter, `make develop PYTHON=python`
skips the Conda step, as in CI.

Tests need no climate data or Lustre access. GitHub CI runs lint and tests.
Use `make help` for development targets; run pool operations through the CLI.
