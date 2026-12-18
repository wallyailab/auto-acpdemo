set -eu
k(){ kubectl -n acp-demo-workloads "$@"; }
k get pipelinerun -l delivery=live
k get pods |grep -E '^delivery-' || true
job=$(k get job -o name |grep delivery-trigger|tail -1)
if [ -n "$job" ];then k logs "$job" 2>&1|tail -3|cut -c1-128;fi
