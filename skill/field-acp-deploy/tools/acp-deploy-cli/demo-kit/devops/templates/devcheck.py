import base64,json,subprocess as sp,urllib.request as u,urllib.parse as p,urllib.error as e
def req(url,secret,key='password',data=None,method=None):
 cred=json.loads(sp.check_output(['kubectl','-n','acp-demo-workloads','get','secret',secret,'-o','json']))['data'][key]
 hdr={'Authorization':'Basic '+base64.b64encode(b'admin:'+base64.b64decode(cred)).decode()}
 if data:hdr['Content-Type']='application/octet-stream'
 if isinstance(data,dict):data=p.urlencode(data).encode()
 try:
  with u.urlopen(u.Request(url,data,headers=hdr,method=method),timeout=6) as r:return r.status,r.read()
 except e.HTTPError as err:return err.code,b''
son='http://__A__:30090/api/'
nex='http://__A__:30081/'
har='http://__B__:30082/api/v2.0/'
print('sonar',req(son+'authentication/validate','sonarqube-root-password')[1][:40])
s,b=req(nex+'service/rest/v1/repositories','nexus-password')
print('nexus',s,[x['name'] for x in json.loads(b)] if s==200 else '')
print('harbor',req(har+'users/current','harbor-password','HARBOR_ADMIN_PASSWORD')[0])
path=nex+'repository/maven-releases/io/alauda/demo/4.4.2/demo-4.4.2-release.txt'
data=b'ACP 4.4.2\n'
if req(path,'nexus-password')[0]==404:print('upload',req(path,'nexus-password',data=data,method='PUT')[0])
print('nexus artifact match',req(path,'nexus-password')==(200,data))
def hr(path,data=None):
 if data is None:return req(har+path,'harbor-password','HARBOR_ADMIN_PASSWORD')
 cred=json.loads(sp.check_output(['kubectl','-n','acp-demo-workloads','get','secret','harbor-password','-o','json']))['data']['HARBOR_ADMIN_PASSWORD']
 hdr={'Authorization':'Basic '+base64.b64encode(b'admin:'+base64.b64decode(cred)).decode(),'Content-Type':'application/json'}
 return u.urlopen(u.Request(har+path,json.dumps(data).encode(),headers=hdr),timeout=6).status
if hr('projects/acp-demo')[0]==404:print('create project',hr('projects',dict(project_name='acp-demo',metadata=dict(public='false'))))
print('harbor project',hr('projects/acp-demo')[0],'health',json.loads(hr('health')[1])['status'])
