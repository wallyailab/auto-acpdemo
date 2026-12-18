#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
run=${1:?run ID}
version=${2:-1.1.0}
out="../../../../../../../work/replay-$run"
python3 - "$run" <<'PYTHON'
import runtime, nodes
from demo_resources import ensure
ensure(check=True, profile="delivery")
runtime.upload()
nodes.configure()
PYTHON
python3 setup.py "$run"
if [ ! -s "$out/release-$version.txt" ];then python3 commit.py "$run" "$version";fi
python3 pipeline.py "$run" --apply
python3 wait.py "$run" "$version"
