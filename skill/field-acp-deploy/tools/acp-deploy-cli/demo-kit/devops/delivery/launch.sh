#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
run=${1:?run ID}
python3 ../../demo_resources.py --profile delivery
exec bash run_pipeline.sh "$@"
