#!/bin/bash
set -eu
exec bash "$(dirname "$0")/devops/run.sh" "$@"
