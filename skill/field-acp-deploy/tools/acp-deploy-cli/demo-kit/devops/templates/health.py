import subprocess as sp,json,urllib.request as req
def get(*args):
    return json.loads(sp.check_output(['kubectl','-n','acp-demo-workloads','get',*args,'-o','json']))
def require(value,name):
    if not value:raise ValueError(name)
result={}
for cr in ['gitlabofficial','sonarqube','harbor','nexus']:
    state=get(cr,'gitlab' if cr=='gitlabofficial' else cr)['status']
    require(any(x['type']=='Running' and str(x['status']).lower()=='true' for x in state['conditions']),cr)
    result[cr]=state['currentVersion']
pn='acp-demo-delivery-03'
for kind,name in [('pipelinerun',pn),('taskrun',pn+'-build'),('taskrun',pn+'-verify')]:
    require(any(c['type']=='Succeeded' and c['status']=='True' for c in get(kind,name)['status']['conditions']),name)
    result[name]='Succeeded'
result['pipelineLog']=sp.check_output(['kubectl','-n','acp-demo-workloads','logs',pn+'-verify-pod','-c','step-verify-endpoint']).decode().strip()
require('Nexus artifact verified' in result['pipelineLog'] and 'Web check passed' in result['pipelineLog'],'pipeline output')
web_port=next(p['nodePort'] for p in get('svc','acp-demo-web')['spec']['ports'] if p['port']==80)
for addr in [f'__A__:{web_port}/healthz' ,'__C__:30083/users/sign_in','__A__:30081/','__A__:30090/api/system/status','__B__:30082/api/v2.0/health']:
    with req.urlopen('http://'+addr,timeout=10) as r:
        require(r.status==200,addr)
        if '30090' in addr:require(json.load(r)['status']=='UP',addr)
        if '30082' in addr:require(json.load(r)['status']=='healthy',addr)
        result[addr]=r.status
print(json.dumps(result,ensure_ascii=False,indent=2))
