set -euo pipefail
export DOCKER_CONFIG="$(mktemp -d)"
trap 'rm -rf "$DOCKER_CONFIG"' EXIT
host=__B__:30082
image=$host/acp-demo/delivery:4.4.2
./crane auth login "$host" --insecure -u admin --password-stdin
tar -C sample -czf "$DOCKER_CONFIG/demo.tar.gz" delivery.py
./crane append --insecure -f "$DOCKER_CONFIG/demo.tar.gz" -t "$image"
./crane digest --insecure "$image"
./crane export --insecure "$image" - |tar -xO delivery.py |cmp - sample/delivery.py
echo PASS
