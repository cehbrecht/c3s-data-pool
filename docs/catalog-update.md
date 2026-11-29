# Update an existing catalog

`update-catalog` enriches an existing catalog rather than discovering files by
scanning a directory. Use it for catalogs with missing or stale file sizes or a
missing `mip_era` column, such as the published CMIP5 catalog.

Run on a host that can read the source pool. The source may be mounted read-only;
only the output directory, local cache and log must be writable.

## Configure input and output

CMIP5 and CORDEX in the DKRZ config already use published `_v2` catalogs with
populated metadata and need no update step. To prepare a later revision, create
a separate `config/catalog-update.toml`, for example:

```toml
[collections.c3s-cordex]
source_catalog = "https://raw.githubusercontent.com/cp4cds/c3s_34g_manifests/refs/heads/master/intake/catalogs/c3s-cordex/c3s-cordex_v20260107_v2.csv.gz"
catalog = "../catalogs/c3s-cordex_v20260107_v3.csv.gz"
mip_era = "CORDEX"
source = "/work/ik1017/C3SCORDEX/data/c3s-cordex"
target = "/work/ik1017/C3SCORDEX_2/data/c3s-cordex"
```

`source_catalog` is the input, `catalog` is the new output, and `source` is the
data root used to obtain sizes. `target` is only needed for pool builds, not for
catalog updates. Relative config paths are resolved from the config directory.

```sh
.conda-env/bin/c3s-data-pool update-catalog \
  --config config/catalog-update.toml --collection c3s-cordex --progress
```

Select exactly one collection. Explicit `--catalog`, `--source`, `--output` and
`--mip-era` values override config defaults. Explicit CLI paths are relative to
the working directory. Existing outputs are still never replaced; choose a new
revision with `--output catalogs/c3s-cordex_v20260107_v3.csv.gz` when needed.

## Explicit command-line inputs

Configuration is optional when all inputs are given directly:

```sh
catalog_url="https://raw.githubusercontent.com/cp4cds/c3s_34g_manifests/refs/heads/master/intake/catalogs/c3s-cmip5/c3s-cmip5_v20240711.csv.gz"

.conda-env/bin/c3s-data-pool update-catalog \
  --catalog "$catalog_url" \
  --source /work/ik1017/C3SCMIP5/data/c3s-cmip5 \
  --output catalogs/c3s-cmip5_v20240711_v2.csv.gz \
  --mip-era CMIP5 \
  --log-file logs/cmip5-catalog-update.log \
  --progress
```

Local `.csv` and `.csv.gz` inputs are also supported. Remote catalogs use the
existing cache; use `--refresh-catalog` to refresh it. CLI paths are relative to
the working directory. Output may be `.csv` or `.csv.gz`.

The command:

- Requires a `path` column and validates every relative file path.
- Follows source symlinks and checks that each source is a regular file.
- Makes one source `stat` call per row, without reading data-file contents.
- Replaces every `size` with the actual size in bytes, including valid zero-byte files.
- Sets every `mip_era` to the explicit supplied value; it does not infer it.
- Preserves other column values, column order, row order and duplicate entries.
  Missing `size` and `mip_era` columns are appended.
- Writes a temporary catalog and publishes it only after every row succeeds.
  Existing output files, including the original input, are never overwritten.

Failures are logged as `ERROR` and later rows are still checked. Any failure
returns non-zero and removes the temporary output; no incomplete final catalog is
published. Resolve missing files or catalog errors and rerun. Interruption also
removes the temporary catalog; an uncatchable termination may leave a hidden
`.c3s-catalog-*.part` file. Data files and the input catalog are not modified.

File logs, timed heartbeats, `--progress`, `--verbose`, `--silent` and `--batch`
work as for other commands. `checked` counts successfully updated rows and volume
is the sum of their actual file sizes. `--output` explicitly authorizes writing
the new catalog; this command has no dry-run or `--apply` mode.

## Run on Levante with Slurm

From the repository root, after creating the update config above:

```sh
sbatch --account=ACCOUNT scripts/levante-update-catalog.sbatch c3s-cordex \
  --config config/catalog-update.toml

tail -F logs/c3s-cordex-catalog-update-batch-JOB_ID.log
```

The [batch script](../scripts/levante-update-catalog.sbatch) requests one CPU for
24 hours. The collection argument selects its configuration and labels the log.
Append `--config config/custom.toml` to use another config; explicit input/output
overrides are also passed to `update-catalog`. It uses `--batch` (silent by default); append
`--verbose` to also print logs to Slurm output. No `--apply` is required or accepted.
Slurm output is `c3s-catalog-update-JOB_ID.out`; detailed logs are
`logs/COLLECTION-catalog-update-batch-JOB_ID.log`. No tmux is needed.

Replace `ACCOUNT` with an authorized Slurm allocation account. You can use the
HTTPS catalog URL as `--catalog` instead. Keep the completed output as a reviewed
snapshot and point the pool config's `catalog` at it before building hardlinks or
copies. Verification then uses the sizes recorded in that snapshot.
