
import base64,json,subprocess as sp,urllib.request as u,urllib.parse as p,urllib.error as e
son='http://__A__:30090/api/'
pwd=base64.b64decode(json.loads(sp.check_output(['kubectl','-n','acp-demo-workloads','get','secret','sonarqube-root-password','-o','json']))['data']['password']).decode()
def post(path,auth,**kw):
 r=u.Request(son+path,p.urlencode(kw).encode(),headers={'Authorization':'Basic '+base64.b64encode(('admin:'+auth).encode()).decode()})
 try:print(path,u.urlopen(r,timeout=5).status)
 except e.HTTPError as err:print(err.code,path)
if not json.loads(u.urlopen(u.Request(son+'authentication/validate',headers={'Authorization':'Basic '+base64.b64encode(('admin:'+pwd).encode()).decode()})).read())['valid']:post('users/change_password','admin',login='admin',previousPassword='admin',password=pwd)
r=u.Request(son+'projects/search?projects=acp-demo',headers={'Authorization':'Basic '+base64.b64encode(('admin:'+pwd).encode()).decode()})
if not json.load(u.urlopen(r,timeout=10))['components']:post('projects/create',pwd,project='acp-demo',name='ACP Delivery Demo')
