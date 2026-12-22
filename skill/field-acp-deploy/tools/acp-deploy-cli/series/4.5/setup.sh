#!/bin/bash
set -eu
source /root/acp45/access
exec bash setup.sh --registry "$address" --username "$user" --password "$password"
