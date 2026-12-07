#!/bin/bash
# Shared implementation sourced by the Slurm build, verify and clean scripts.
method="$1"
shift
config="config/dkrz.toml"
collection="c3s-cmip6"
collection_set=false
mode="dry-run"
if [[ "$method" == verify ]]; then
    mode="verify"
fi
mode_set=false
console_option=""
subdir=""

usage() {
    local build_options="[--apply|--dry-run] "
    local console_options="[--verbose|--silent|--progress]"
    if [[ "$method" == verify ]]; then
        build_options=""
    fi
    if [[ "$method" == clean ]]; then
        build_options="[--subdir PATH] ${build_options}"
        console_options="[--verbose|--silent]"
    fi
    echo "Usage: sbatch --account=ACCOUNT scripts/levante-${method}.sbatch [COLLECTION] [--config FILE] ${build_options}${console_options}" >&2
    exit 2
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --config)
            [[ $# -ge 2 && -n "$2" && "$2" != --* ]] || usage
            config="$2"
            shift 2
            ;;
        --apply|--dry-run)
            [[ "$method" != verify ]] || usage
            [[ "$mode_set" == false ]] || usage
            mode="${1#--}"
            mode_set=true
            shift
            ;;
        --subdir)
            [[ "$method" == clean && $# -ge 2 && -n "$2" && "$2" != --* && -z "$subdir" ]] || usage
            subdir="$2"
            shift 2
            ;;
        --verbose|--silent|--progress)
            [[ -z "$console_option" ]] || usage
            [[ "$method" != clean || "$1" != --progress ]] || usage
            console_option="$1"
            shift
            ;;
        --*) usage ;;
        *)
            [[ "$collection_set" == false && -n "$1" && "$1" != */* ]] || usage
            collection="$1"
            collection_set=true
            shift
            ;;
    esac
done

mkdir -p logs
log_mode="$mode"
if [[ "$method" == clean ]]; then
    log_mode="clean-${mode}"
fi
log_file="logs/${collection}-${log_mode}-batch-${SLURM_JOB_ID}.log"

if [[ "$method" == verify ]]; then
    set -- verify --config "$config" --collection "$collection" --batch
elif [[ "$method" == clean ]]; then
    set -- clean --config "$config" --collection "$collection" "--$mode" --batch
    if [[ -n "$subdir" ]]; then
        set -- "$@" --subdir "$subdir"
    fi
else
    set -- build --config "$config" --collection "$collection" "--$mode" "--$method" --batch
fi
if [[ -n "$console_option" ]]; then
    set -- "$@" "$console_option"
fi
exec .conda-env/bin/c3s-data-pool "$@" --log-file "$log_file"
