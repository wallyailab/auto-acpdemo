#!/bin/bash
set -eu
exec python3 "$(dirname "$0")/devops/demo.py" "$@"
