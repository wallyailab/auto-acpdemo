path='apps/v1/namespaces/{ns}/deployments/delivery-live'
rev=os.environ['REV']
digest=os.environ['DIGEST']
if not re.fullmatch('[0-9a-f]{40}',rev) or not re.fullmatch('sha256:[0-9a-f]{64}',digest):raise ValueError('bad release')
image=os.environ['REGISTRY']+'/acp-demo/release@'+digest
def setimage(value):
    return api(path,dict(spec=dict(replicas=1,template=dict(spec=dict(containers=[dict(name='web',image=value)])))),'PATCH')['metadata']['generation']
old=api(path)['spec']['template']['spec']['containers'][0]['image']
gen=setimage(image)
print('Deploy',image,flush=True)
try:
    for i in range(80):
        d=api(path)
        s=d['status']
        if d['metadata']['generation']!=gen:raise RuntimeError('another rollout started')
        if s.get('observedGeneration')==gen and s.get('updatedReplicas')==s.get('availableReplicas')==s.get('replicas')==1:
            print('Rollout ready',gen)
            break
        time.sleep(3)
    else:raise TimeoutError('rollout')
except Exception:
    if api(path)['metadata']['generation']==gen:setimage(old)
    raise
