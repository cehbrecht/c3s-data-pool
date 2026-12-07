#!/bin/bash
#SBATCH --job-name=c3s-clean
#SBATCH --partition=shared
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --time=04:00:00
#SBATCH --output=c3s-clean-%j.out

# Submit from the repository root; preview ScenarioMIP, then apply after review:
# sbatch --account=ACCOUNT scripts/levante-clean.sbatch c3s-cmip6 --subdir ScenarioMIP
# sbatch --account=ACCOUNT scripts/levante-clean.sbatch c3s-cmip6 --subdir ScenarioMIP --apply
# ACCOUNT is a Slurm allocation account (e.g. bk1088), not a username.
# Defaults: c3s-cmip6, config/dkrz.toml, entire collection target, dry-run, silent.
# Optional: --config FILE, --verbose or --silent. Always runs with --batch.
# Rules come from [clean] and optional [collections.NAME.clean] overrides.
# Deletes matching entries only with --apply, including real latest directory contents.
# Logs: logs/COLLECTION-clean-MODE-batch-JOB_ID.log (MODE=dry-run or apply).
set -euo pipefail

cd "${SLURM_SUBMIT_DIR:?Submit this script using sbatch from the repository root}"
source scripts/levante-build.sh clean "$@"
