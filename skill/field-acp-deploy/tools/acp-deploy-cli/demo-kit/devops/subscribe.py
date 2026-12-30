import json,subprocess as s,time,sys
def get(*a):
 p=s.run(['kubectl','get',*a,'--ignore-not-found','-o','json'],stdout=s.PIPE,stderr=s.PIPE,check=True)
 return json.loads(p.stdout or b'{}')
def create(kind,meta,spec=None):
 d=dict(apiVersion='operators.coreos.com/v1alpha1' if spec else 'v1',kind=kind,metadata=meta)
 if spec:d['spec']=spec
 s.run(['kubectl','create','-f','-'],input=json.dumps(d).encode(),check=True)
name,channel,version=sys.argv[1:]
for i in range(90):
 try:pm=get('packagemanifests.packages.operators.coreos.com',name)
 except s.CalledProcessError as exc:
  transient=(b"not found",b"doesn't have a resource type",b"unable to handle",b"timeout",b"unavailable",b"connection reset",b"unexpected eof")
  if i==89 or not any(x in (exc.stderr or b"").lower() for x in transient):raise
  time.sleep(5);continue
 choice=[x for x in pm.get('status',{}).get('channels',[]) if x['name']==channel and x['currentCSV'].endswith('.'+version)]
 if len(choice)==1:break
 time.sleep(5)
else:raise RuntimeError(name+' catalog not synchronized')
c=choice[0];csv=c['currentCSV']
ns=c['currentCSVDesc'].get('annotations',{}).get('operatorframework.io/suggested-namespace') or {'connectors-operator':'connectors-operator','tektoncd-operator':'tekton-operator'}.get(name,name.removesuffix('-operator'))
if not get('ns',ns):
 try:create('Namespace',{'name':ns})
 except s.CalledProcessError:
  if not get('ns',ns):raise
print(ns,csv,flush=True)
n=['-n',ns];sub='subscriptions.operators.coreos.com'
config={}
if name in ('harbor-ce-operator','nexus-ce-operator','sonarqube-ce-operator'):
 config=dict(resources=dict(requests=dict(cpu='80m',memory='256Mi'),limits=dict(cpu='1',memory='1Gi')))
if not get(sub,name,*n):create('Subscription',dict(name=name,namespace=ns,annotations={'cpaas.io/target-namespaces':''}),dict(name=name,channel=channel,source='platform',sourceNamespace='cpaas-system',config=config,startingCSV=csv,installPlanApproval='Manual'))
for i in range(150):
 obj=get(sub,name,*n);status=obj.get('status',{})
 if obj['spec']['name']!=name or obj['spec'].get('startingCSV')!=csv or obj['spec'].get('source')!='platform' or obj['spec'].get('channel')!=channel or obj['spec'].get('sourceNamespace')!='cpaas-system':raise RuntimeError('subscription conflict '+name)
 if status.get('installedCSV')==csv and get('csv',csv,*n).get('status',{}).get('phase')=='Succeeded':
  print('Ready',csv);break
 plan=status.get('installPlanRef',{}).get('name')
 if not plan and i>0 and i%5==0 and any(
     c.get('reason')=='ConstraintsNotSatisfiable' and 'no operators found in package '+name in c.get('message','')
     for c in status.get('conditions',[])):
  retry=s.run(['kubectl',*n,'annotate',sub,name,'demo.acp/recheck='+str(time.time_ns()),'--overwrite'],stderr=s.PIPE)
  if retry.returncode and not any(msg in retry.stderr for msg in (
      b'could not find the requested resource (get packagemanifests.',
      b'unable to handle the request (get packagemanifests.')):
   retry.check_returncode()
 if plan:
  ip=get('installplans.operators.coreos.com',plan,*n)
  if not ip['spec'].get('approved'):
   if ip['spec']['clusterServiceVersionNames']!=[csv]:raise RuntimeError('installation plan conflict '+name)
   s.run(['kubectl',*n,'patch','installplans.operators.coreos.com',plan,'--type=merge','-p','{"spec":{"approved":true}}'],check=True)
 time.sleep(6)
else:raise RuntimeError('install timeout '+name)
