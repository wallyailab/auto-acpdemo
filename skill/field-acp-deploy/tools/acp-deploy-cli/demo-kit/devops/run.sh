#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
umask 077
step=${1:-render}
shift || :
if [[ "$step" == all || "$step" == create ]];then
  : "${CTYUN_RELAY_AK:?missing CTYUN_RELAY_AK}"
  : "${CTYUN_RELAY_SK:?missing CTYUN_RELAY_SK}"
  if [[ $# == 0 || "$1" == --* ]]; then
    set -- "quick-acp-$(date +%Y%m%d-%H%M%S)-$(python3 -c 'import secrets; print(secrets.token_hex(2))')" "$@"
  fi
fi
echo "$step ${1:-}"
if [[ "$step" == recover ]]; then exec python3 recover.py "$@"; fi
if python3 -u demo.py "$step" "$@"; then exit 0; else rc=$?; fi
if [[ "$step" == all || "$step" == deploy ]]; then
  if [[ -n "${CTYUN_RELAY_AK:-}" && -n "${CTYUN_RELAY_SK:-}" ]]; then
    python3 recover.py "$1" && exit 0
  fi
fi
exit "$rc"
