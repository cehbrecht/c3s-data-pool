#!/bin/bash
#SBATCH --job-name=c3s-check
#SBATCH --partition=shared
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --time=24:00:00
#SBATCH --output=c3s-check-%j.out
set -euo pipefail

# Submit from the repository root. Additional arguments go to check.
cd "${SLURM_SUBMIT_DIR:?Submit with sbatch from the repository root}"
exec .conda-env/bin/c3s-data-pool check --config config/dkrz.toml \
    --collection c3s-cmip6 --batch --log-file "logs/c3s-check-${SLURM_JOB_ID}.log" "$@"
