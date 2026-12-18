"""Run on the demo cluster using an explicit kubectl context and namespace."""
import argparse, json, subprocess, time, uuid
from pathlib import Path

def kub(*args, data=None, missing=False):
    cmd=['kubectl','--context',a.context,'-n',a.namespace,'--request-timeout=25s',*args]
    r=subprocess.run(cmd,input=data,capture_output=True,text=True,timeout=45)
    if r.returncode:
        if missing and '(NotFound)' in r.stderr:return ''
        raise RuntimeError(r.stderr[:300])
    return r.stdout.strip()

def get(kind,name,missing=False):
    return json.loads(kub('get',kind,name,'-o','json',missing=missing) or '{}')

def owned(resource, demo):
    labels=resource['metadata']['labels']
    if labels.get('app.kubernetes.io/managed-by')!='acp-autodemo' or labels.get('acp.autodemo/demo-id')!=demo:
        raise ValueError('Resource not owned by requested demo')

def wait(check,seconds):
    end=time.monotonic()+seconds
    while time.monotonic()<end:
        state=check()
        if state:return state
        time.sleep(6)
    raise TimeoutError(check.__name__)

def storage():
    name='acp-demo-stateful-0'
    sts=get('sts','acp-demo-stateful')
    owned(sts,'stateful-storage')
    def ready():
        p=get('pod',name,True)
        if not p or p['metadata'].get('deletionTimestamp'):return
        owned(p,'stateful-storage')
        if not any(r['uid']==sts['metadata']['uid'] for r in p['metadata']['ownerReferences']):raise ValueError('unexpected Pod controller')
        if any(c['type']=='Ready' and c['status']=='True' for c in p['status'].get('conditions',[])):return p['metadata']['uid']
    old=wait(ready,120)
    pvc='data-'+name
    before=get('pvc',pvc)
    if before['status']['phase']!='Bound':raise ValueError('PVC not bound')
    nonce=uuid.uuid4().hex
    path='/data/probe-'+nonce
    kub('exec',name,'--','sh','-ec',f'echo {nonce} > {path} && sync')
    if ready()!=old:raise ValueError('Pod changed before exercise')
    kub('delete','pod',name,'--wait=false')
    def replacement():
        uid=ready()
        return uid if uid!=old else None
    new=wait(replacement,300)
    if kub('exec',name,'--','cat',path)!=nonce or get('pvc',pvc)['metadata']['uid']!=before['metadata']['uid']:
        raise ValueError('Data or PVC identity changed')
    kub('exec',name,'--','rm',path)
    return dict(oldPodUID=old,newPodUID=new,pvcUID=before['metadata']['uid'],dataPreserved=True)

def hpa():
    name='acp-demo-hpa'
    autoscaler=get('hpa',name)
    owned(autoscaler,'hpa')
    owned(get('svc',name),'hpa')
    low=autoscaler['spec']['minReplicas']
    if autoscaler['spec']['maxReplicas']<=low:raise ValueError('no scale range')
    def sample():
        obj=get('deploy',name)
        owned(obj,'hpa')
        h=get('hpa',name)
        owned(h,'hpa')
        s=h.get('status',{})
        cpu=next((m['resource']['current'].get('averageUtilization') for m in s.get('currentMetrics',[]) if m.get('resource',{}).get('name')=='cpu'),None)
        row=dict(cpu=cpu,ready=obj['status'].get('readyReplicas',0),desired=s.get('desiredReplicas'),replicas=obj['spec']['replicas'])
        print(json.dumps(row),flush=True)
        return row
    def baseline():
        r=sample()
        if r['cpu'] is not None and r['ready']==r['desired']==r['replicas']==low:return r
    before=wait(baseline,420)
    probe='hpa-load-'+uuid.uuid4().hex[:10]
    labels={'app.kubernetes.io/managed-by':'acp-autodemo','acp.autodemo/demo-id':'hpa-probe'}
    cmd='wget -qO- http://acp-demo-hpa/healthz | grep -q ok || exit 1; for i in 1 2 3 4; do (while wget -qO /dev/null http://acp-demo-hpa/; do :; done) & done; wait'
    job={'apiVersion':'batch/v1','kind':'Job','metadata':{'name':probe,'labels':labels},'spec':{'activeDeadlineSeconds':210,'ttlSecondsAfterFinished':120,'backoffLimit':0,'template':{'metadata':{'labels':labels},'spec':{'automountServiceAccountToken':False,'restartPolicy':'Never','containers':[{'name':'load','image':a.image,'imagePullPolicy':'IfNotPresent','command':['sh','-c',cmd],'resources':{'limits':{'cpu':'250m','memory':'48Mi'}}}]}}}}
    uid=kub('create','-f','-','-o','jsonpath={.metadata.uid}',data=json.dumps(job))
    def scaled():
        r=sample()
        if r['ready']>low and (r['desired'] or 0)>low and get('job',probe)['status'].get('active'):return r
    try:peak=wait(scaled,180)
    finally:
        live=get('job',probe,True)
        if live and live['metadata']['uid']==uid:
            owned(live,'hpa-probe')
            kub('delete','job',probe,'--wait=false')
    return dict(before=before,peak=peak,restored=wait(baseline,540))

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--context',required=True)
    parser.add_argument('--namespace',required=True)
    parser.add_argument('--image',required=True)
    parser.add_argument('case',choices=['storage','hpa'])
    a=parser.parse_args()
    result=storage() if a.case=='storage' else hpa()
    print(json.dumps({'status':'PASS','case':a.case,'evidence':result}))
