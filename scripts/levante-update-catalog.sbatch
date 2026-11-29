#!/bin/bash
#SBATCH --job-name=c3s-catalog-update
#SBATCH --partition=shared
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --time=1-00:00:00
#SBATCH --output=c3s-catalog-update-%j.out

# Submit from the repository root; ACCOUNT is your Slurm allocation account:
# sbatch --account=ACCOUNT scripts/levante-update-catalog.sbatch c3s-cordex \
#   --config config/catalog-update.toml
# Create the update config first; see docs/catalog-update.md.
# CMIP5 and CORDEX already use published _v2 catalogs and need no update step.
# Update defaults: source_catalog, catalog (output), source, mip_era.
# Append --config config/custom.toml or explicit --catalog/--source/--output/--mip-era overrides.
# Append --verbose for console logs. Existing catalog outputs are never replaced.
# No --apply: this command writes a new catalog, not data files.
set -euo pipefail

if [[ $# -lt 1 || -z "$1" || "$1" == -* || "$1" == */* ]]; then
    echo "Usage: sbatch --account=ACCOUNT scripts/levante-update-catalog.sbatch COLLECTION [--config FILE] [OPTIONS]" >&2
    exit 2
fi
collection="$1"
shift

cd "${SLURM_SUBMIT_DIR:?Submit this script using sbatch from the repository root}"
mkdir -p logs
log_file="logs/${collection}-catalog-update-batch-${SLURM_JOB_ID}.log"

exec .conda-env/bin/c3s-data-pool update-catalog \
    --config config/dkrz.toml --collection "$collection" "$@" --batch --log-file "$log_file"
