from runtime import *
import re,urllib.request as u,time
name=sys.argv[2]
if not re.fullmatch('delivery-[a-z0-9-]+',name):raise ValueError(name)
def get(command):return master(k+command,quiet=True).decode()
r=json.loads(get('get pipelinerun '+name+' -o json'))
s=r['status']
if r['spec']['pipelineRef']['name']!='delivery-live' or not any(c['type']=='Succeeded' and c['status']=='True' for c in s['conditions']):raise RuntimeError('PipelineRun not successful')
rev=r['spec']['params'][0]['value']
details=dict(run=name,commit=rev,started=s['startTime'],finished=s['completionTime'])
for task in ['build','rollout','verify']:
    taskname=name+'-'+task
    result=json.loads(get('get taskrun '+taskname+' -o json'))['status']
    if not all(step['terminated']['exitCode']==0 for step in result['steps']):raise RuntimeError(task)
    details[task]=[x['name'] for x in result['steps']]
    for item in result.get('results',[]):details[item['name']]=item['value']
logs=get('logs '+name+'-build-pod --all-containers=true')
details['proof']=[line for line in logs.splitlines() if any(s in line for s in ['GitLab checked out','QUALITY GATE STATUS:','Compiled ','Nexus round trip OK','Harbor verified'])]
if len(details['proof'])!=5 or 'QUALITY GATE STATUS: PASSED' not in logs:raise RuntimeError('missing proof')
deployment=json.loads(get('get deployment delivery-live -o json'))
expected=host+'/acp-demo/release@'+details['digest']
if deployment['spec']['template']['spec']['containers'][0]['image']!=expected:raise RuntimeError('deployment mismatch')
details['image']=expected
details['url']='http://'+d.ip['A']+':32101/'
details['response']=json.load(u.urlopen(details['url']+'version',timeout=10))
if details['response']!=dict(commit=rev,version=details['version']):raise RuntimeError('HTTP mismatch')
(d.out/(name+'.json')).write_text(json.dumps(details,indent=2))
print(json.dumps(details,indent=2))
d.handoff.devops(d.out, d.ip, details)
