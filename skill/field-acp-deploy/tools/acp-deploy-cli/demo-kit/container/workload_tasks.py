"""Container demo hosted on the DevOps workload cluster."""
import json
import shlex
import subprocess as sp
from concurrent.futures import ThreadPoolExecutor
import yaml
import handoff


def deploy(ctx, full=True):
    if full:
        ctx.master("kubectl get --raw /apis/metrics.k8s.io/v1beta1/nodes | grep -q timestamp")
    ctx.call(ctx.py, "demo.py", "apply", *([] if full else ["--demo", "web-basic"]))
    ctx.master("kubectl -n " + ctx.ns + " rollout status deploy/acp-demo-web --timeout=360s")
    if full:
        ctx.master("kubectl -n metallb-system get metallb.metallb.io metallb")
        ctx.apply("exposure.yaml")


def verify(ctx):
    ns,master,out,ip,py,check=ctx.ns,ctx.master,ctx.out,ctx.ip,ctx.py,ctx.check
    k='kubectl -n '+ns+' '
    master(k+'rollout restart deploy/acp-demo-observe && '+k+'rollout status deploy/acp-demo-observe --timeout=240s')
    image=yaml.safe_load((out/'env.yaml').read_text())['registry']['images']['worker']
    def exercise(case):
        data=master('python3 - --context "$(kubectl config current-context)" --namespace '+ns+' --image '+shlex.quote(image)+' '+case,(out/'exercise.py').read_bytes(),True)
        (out/(case+'.exercise.log')).write_bytes(data)
    with ThreadPoolExecutor(2) as pool:
        hpa=pool.submit(exercise,'hpa')
        before=set((out/'.acp-demo/runs').glob('*.json'))
        with (out/'verify.log').open('w') as log:
            rc=sp.run([py,'demo.py','verify','--exercise'],cwd=out,stdout=log,stderr=sp.STDOUT).returncode
        check(rc in [0,1] and set((out/'.acp-demo/runs').glob('*.json'))-before,'no new verification report')
        exercise('storage')
        hpa.result()
    report(out,check)
    handoff.container(out, master, ip["A"], ns, "9 项容器演练通过")
def report(folder,check):
    def read(path):return json.loads(path.read_text())
    cli=next(p for p in sorted((folder/'.acp-demo/runs').glob('*.json'),reverse=True) if read(p).get('operation')=='verify')
    j=read(cli)
    check(j['operation']=='verify' and j['simulated'] is False and len(j['demos'])==9,'require live verify')
    checks=j['checks']
    for case,ident in [('storage','stateful-storage'),('hpa','hpa')]:
        evidence=json.loads((folder/(case+'.exercise.log')).read_text().strip().splitlines()[-1])
        check(evidence['status']=='PASS' and evidence['case']==case,case)
        for item in checks:
            if item['name']==ident+'/exercise' and item['status']=='BLOCKED':
                item.update(status='PASS',detail=evidence['evidence'],source=case+'.exercise.log')
    check({'hpa/exercise','stateful-storage/exercise','network-policy/allow-deny','release-rollback/v2-and-rollback'} <= {x['name'] for x in checks} and all(x['status']=='PASS' for x in checks) and len(checks)>=55,'inspect '+str(cli))
    result=dict(status='PASS',source=cli.name,demos=j['demos'],checked_at=j['checked_at'],checks=checks)
    (folder/'container-evidence.json').write_text(json.dumps(result,ensure_ascii=False,indent=2))
    print(len(checks),'checks passed')
