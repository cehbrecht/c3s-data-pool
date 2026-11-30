#!/bin/bash
#SBATCH --job-name=c3s-cordex-recovery
#SBATCH --partition=shared
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --time=04:00:00
#SBATCH --output=c3s-cordex-recovery-%j.out

# After the CORDEX pool swap; uses the active C3SCORDEX, not C3SCORDEX_2.
# Dry-run: sbatch --account=ACCOUNT scripts/levante-recover-cordex.sbatch
# Recover: sbatch --account=ACCOUNT scripts/levante-recover-cordex.sbatch --apply
# Downloads only the four manifest entries (~3.98 GB); replaces only empty files.
set -euo pipefail
cd "${SLURM_SUBMIT_DIR:?Submit from the repository root}"
mkdir -p logs
exec .conda-env/bin/python -m c3s_data_pool.recovery \
    --manifest config/c3s-cordex_v20260107_v2_recovery.csv \
    --target /work/ik1017/C3SCORDEX/data/c3s-cordex \
    --catalog https://raw.githubusercontent.com/cp4cds/c3s_34g_manifests/refs/heads/master/intake/catalogs/c3s-cordex/c3s-cordex_v20260107_v2.csv.gz \
    --output-catalog catalogs/c3s-cordex_v20260107_v3.csv.gz \
    --log-file "logs/c3s-cordex-recovery-batch-${SLURM_JOB_ID}.log" \
    "$@"
