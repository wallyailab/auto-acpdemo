set -euo pipefail
k(){ kubectl -n "$ns" "$@"; }
ns=$1
pod=acp-demo-stateful-0
claim=data-$pod
test "$(k get sts acp-demo-stateful -o jsonpath='{.metadata.labels.app\.kubernetes\.io/managed-by}')" = acp-autodemo
test "$(k get sts acp-demo-stateful -o jsonpath='{.metadata.labels.acp\.autodemo/demo-id}')" = stateful-storage
test "$(k get sts acp-demo-stateful -o jsonpath='{.spec.volumeClaimTemplates[0].spec.storageClassName}')" = ''
test "$(k get pvc "$claim" -o jsonpath='{.spec.storageClassName}')" = topolvm
test "$(k get pod "$pod" -o jsonpath='{.spec.containers[0].volumeMounts[?(@.name=="data")].mountPath}')" = /data
before=$(k get pod "$pod" -o jsonpath='{.metadata.uid}')
pv=$(k get pvc "$claim" -o jsonpath='{.spec.volumeName}')
test -n "$pv"
file=$(k exec "$pod" -- mktemp /data/acceptance.XXXXXX)
k exec "$pod" -- sh -ec 'echo "$1" > "$2"; sync' sh "$before" "$file"
echo "before=$before pv=$pv"
k rollout restart sts/acp-demo-stateful
k rollout status sts/acp-demo-stateful --timeout=240s
after=$(k get pod "$pod" -o jsonpath='{.metadata.uid}')
test "$before" != "$after"
test "$(k get pvc "$claim" -o jsonpath='{.spec.volumeName}')" = "$pv"
test "$(k exec "$pod" -- cat "$file")" = "$before"
k exec "$pod" -- rm "$file"
echo "after=$after pv=$pv persistence=PASS"
