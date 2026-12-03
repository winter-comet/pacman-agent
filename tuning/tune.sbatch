#!/bin/bash -l
#SBATCH --job-name=pac-tune
#SBATCH --partition=all
#SBATCH --reservation=fri
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=64
#SBATCH --mem=32G
#SBATCH --time=1:00:00
#SBATCH --output=tuning/slurm-%j.out

set -e
cd "$SLURM_SUBMIT_DIR"
module load Python  # The same Python module the venv was created with

# NOTE: --minutes should always be below --time
venv/bin/python harness/tune.py --run-dir "harness/runs/$SLURM_JOB_ID" --rounds 1000 --minutes 60 "$@"
