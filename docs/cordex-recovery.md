# Recover the four empty CORDEX files

The published `_v2` catalog records four genuine zero-byte files at DKRZ.
IPSL has non-empty files at the same versioned paths. Their sizes and HDF5
signatures were checked on November 30, 2026. The four paths, URLs and expected
sizes are in [the recovery manifest](../config/c3s-cordex_v20260107_v2_recovery.csv), totalling
3,978,051,630 bytes (3.98 GB).

Use the [recovery batch job](../scripts/levante-recover-cordex.sbatch) after the
verified pool has been swapped to the active `C3SCORDEX` path. It requests one CPU
for four hours. From the repository root on Levante:

```sh
# Inspect the plan; no downloads or data/catalog writes.
sbatch --account=ACCOUNT scripts/levante-recover-cordex.sbatch

# Recover the files explicitly.
sbatch --account=ACCOUNT scripts/levante-recover-cordex.sbatch --apply
tail -F logs/c3s-cordex-recovery-batch-JOB_ID.log
```

Replace `ACCOUNT` with an authorized Slurm allocation account. Slurm output is
`c3s-cordex-recovery-JOB_ID.out`. No Slurm account is hardcoded; no tmux is needed.
Submit only one apply job at a time and keep the affected paths stable during it.

The job targets `/work/ik1017/C3SCORDEX/data/c3s-cordex`, not `C3SCORDEX_2`.
Each download goes into a temporary file beside its destination. The job checks
the received byte count against the manifest and checks the NetCDF/HDF5 header,
flushes the download to disk, then atomically replaces the empty directory entry.
It never writes through the old inode, so any other hardlinks to the old empty
file stay empty. Missing destinations can also be created. Destination symlinks
and non-regular files are rejected. Non-empty files are never overwritten:
matching size/header files are skipped on restart; other files are conflicts.

Failures are logged and later files are attempted. Completed recoveries remain;
failed temporary downloads are removed. A rerun can finish the rest. An
uncatchable termination can leave `.c3s-recovery-*.part` files. Size/header checks
are not full NetCDF validation or checksum comparison with an authoritative IPSL
checksum; a recognized HDF5 signature alone does not establish valid NetCDF content.

After all four recoveries succeed, the job writes:

```text
catalogs/c3s-cordex_v20260107_v3.csv.gz
```

It reads the published `_v2` catalog and updates only the four sizes, preserving
other rows and metadata. Existing catalogs are never overwritten. The new catalog
is local; nothing is uploaded to GitHub. If catalog creation fails after recovery,
the complete data files remain and a rerun skips them while retrying the catalog.

Verify the active pool using the new local catalog:

```sh
sbatch --account=ACCOUNT scripts/levante-verify.sbatch c3s-cordex \
  --config config/cordex-recovery-verify.toml
```

This separate verification config deliberately targets the active pool: the main
DKRZ config still targets `C3SCORDEX_2` for the next cleanup. After review, publish
the `_v3` catalog in the manifests repository and update the main catalog URL.
