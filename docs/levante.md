# Batch jobs on Levante

From the repository root on a login node, submit the
[batch script](../scripts/levante-copy.sbatch):

```sh
# Dry-run (default).
sbatch --account=ACCOUNT scripts/levante-copy.sbatch c3s-cmip6
# Create independent copies.
sbatch --account=ACCOUNT scripts/levante-copy.sbatch c3s-cmip6 --apply
sbatch --account=ACCOUNT scripts/levante-copy.sbatch c3s-cmip6-decadal --apply
squeue -u "$USER"
# Replace JOB_ID with the number returned by sbatch.
tail -F logs/c3s-cmip6-apply-batch-JOB_ID.log
```

Both scripts accept `[COLLECTION] [--config FILE] [--apply|--dry-run]` and optional
`--verbose`, `--silent` or `--progress`. They share the same argument parser.
The default config is `config/dkrz.toml` and the default collection is `c3s-cmip6`.
For example, append `--config config/custom.toml` to select another config.

Both scripts default to dry-run; add `--apply` explicitly to create files.
`--dry-run` is also accepted explicitly. They run with `--batch` (silent by
default), and each requests one CPU for 24 hours.
Replace `ACCOUNT` with an authorized Slurm allocation account, such as `bk1088`;
this is not your login username or necessarily the storage project `ik1017`.
Neither script hardcodes an account. Pass `--account` before the script path so
Slurm handles it at submission. Review the config before submission. Conda must already
be installed in `.conda-env`. Slurm runs the job on a compute node; you can log out
without tmux. Slurm output goes to `c3s-copy-JOB_ID.out` in the repository root.

Each submission keeps one detailed log named `logs/COLLECTION-MODE-batch-JOB_ID.log`,
where `MODE` is `dry-run` or `apply`. The log includes progress, errors and the
selected copy/hardlink method. To extract failures from a session:

```sh
grep ' ERROR ' logs/c3s-cmip6-apply-batch-JOB_ID.log
```

Resubmit with `--apply` after an interruption to skip existing files with matching sizes. After
a successful build, run `verify` for that collection before removing sources.

For hardlinks, use the same arguments as for copies:

```sh
sbatch --account=ACCOUNT scripts/levante-hardlink.sbatch c3s-cmip6
sbatch --account=ACCOUNT scripts/levante-hardlink.sbatch c3s-cmip6 --apply
tail -F logs/c3s-cmip6-apply-batch-JOB_ID.log
```

The hardlink script also requests one CPU for 24 hours and
uses `--batch` to run without prompting or console progress. Slurm
output goes to `c3s-hardlink-JOB_ID.out`. Both scripts keep detailed logs in
`logs/`; append `--verbose` to the submission arguments to also include detailed
logs in its Slurm output.
The DKRZ config uses the published CMIP5 and CORDEX `_v2` catalogs directly.
For Atlas, add its config entry first.
To retain only catalog-listed files, choose a separate, empty target on the same
filesystem. The script creates hardlinks and leaves all source files and any
existing target files untouched; it does not prune an existing pool. Your account
must have permission to create the source hardlinks and write the target.
Verify the new pool and switch consumers before separately retiring the old pool.

## Build a clean CMIP5 pool

The config uses the published `c3s-cmip5_v20240711_v2.csv.gz` directly; no local
catalog update is required. Submit:

```sh
sbatch --account=ACCOUNT scripts/levante-hardlink.sbatch c3s-cmip5 --apply
tail -F logs/c3s-cmip5-apply-batch-JOB_ID.log
# After the build completes successfully:
sbatch --account=ACCOUNT scripts/levante-verify.sbatch c3s-cmip5
tail -F logs/c3s-cmip5-verify-batch-JOB_ID.log
```

Source: `/work/ik1017/C3SCMIP5/data/c3s-cmip5`.
New target: `/work/ik1017/C3SCMIP5_2/data/c3s-cmip5`.
Expect 171,687 catalog entries if using the November 28 updated snapshot.
Hardlinks reuse the original file contents; directories and links require metadata
space. Leave consumers on the original pool until both build and verify succeed.
This does not delete surplus files or reclaim space automatically.

## Build a clean CORDEX pool

The config now uses the published `c3s-cordex_v20260107_v2.csv.gz`, including
source-file sizes and `mip_era`. No catalog-update step is needed. Build the separate pool:

```sh
sbatch --account=ACCOUNT scripts/levante-hardlink.sbatch c3s-cordex --apply
tail -F logs/c3s-cordex-apply-batch-JOB_ID.log
# After the hardlink build succeeds:
sbatch --account=ACCOUNT scripts/levante-verify.sbatch c3s-cordex
tail -F logs/c3s-cordex-verify-batch-JOB_ID.log
```

Source: `/work/ik1017/C3SCORDEX/data/c3s-cordex`.
New target: `/work/ik1017/C3SCORDEX_2/data/c3s-cordex`.
The current pool remains intact. After verification, coordinate a directory swap
and test Rook before deleting the old pool, as for CMIP5. Pool size alone does not
predict how much space can be reclaimed; compare the completed catalog volume.

After the swap, use the [four-file CORDEX recovery job](cordex-recovery.md) to
replace the known empty files from IPSL and write a corrected local `_v3` catalog.

## Check completion and verify

Submit verification on a compute node, independently for each collection:

```sh
sbatch --account=ACCOUNT scripts/levante-verify.sbatch c3s-cmip6
sbatch --account=ACCOUNT scripts/levante-verify.sbatch c3s-cmip6-decadal
tail -F logs/c3s-cmip6-verify-batch-JOB_ID.log
sacct -j JOB_ID --format=JobID,State,ExitCode,Elapsed
```

The [verify script](../scripts/levante-verify.sbatch) requests one CPU for four
hours and uses `--batch`. It accepts the same collection, `--config` and console
options as the build scripts, but no `--apply` or `--dry-run`. Logs are named
`logs/COLLECTION-verify-batch-JOB_ID.log`; Slurm output is `c3s-verify-JOB_ID.out`.
Require `COMPLETED`, exit `0:0`, and a summary with all entries verified and no errors.

Keep original data until the builds and verification succeed. Verify checks
file types and sizes, not checksums. After a failed or timed-out job, resolve
errors and resubmit with `--apply`; completed files are retained.

## Clean transfer artifacts

Use the cleanup rules in `config/dkrz.toml`, scoped to ScenarioMIP:

```sh
# Preview; no data is deleted.
sbatch --account=ACCOUNT scripts/levante-clean.sbatch c3s-cmip6 --subdir ScenarioMIP
tail -F logs/c3s-cmip6-clean-dry-run-batch-JOB_ID.log
# After the preview finishes and its matches have been reviewed:
sbatch --account=ACCOUNT scripts/levante-clean.sbatch c3s-cmip6 --subdir ScenarioMIP --apply
tail -F logs/c3s-cmip6-clean-apply-batch-JOB_ID.log
```

The script requests one CPU for four hours. Defaults are dry-run and silent batch
output. Add `--verbose` for detailed Slurm output (`c3s-clean-JOB_ID.out`).
Omitting `--subdir` scans the entire collection target; `--config FILE` selects
another config. No catalog is downloaded. With the example rules, cleanup removes
`latest` directories/symlinks and `*.paths.txt` files/symlinks without following
symlinks. Real `latest` directory contents are deleted. Other versioned data remains.
