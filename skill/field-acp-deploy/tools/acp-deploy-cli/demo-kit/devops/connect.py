"""Run on the administrator node. Never emit tokens or API responses."""
import base64, json, requests, subprocess, sys, secrets
NS='acp-java'
def kub(*args,obj=None):
    return subprocess.check_output(['kubectl','-n',NS,*args],input=json.dumps(obj).encode() if obj else None)
def resource(kind,name,api='v1',**fields):
    return dict(apiVersion=api,kind=kind,metadata=dict(name=name,namespace=NS),**fields)
def apply(obj):
    kub('apply','--server-side','--field-manager=java-demo','-f','-',obj=obj)
def read(name,key='password'):
    return base64.b64decode(json.loads(kub('get','secret',name,'-o','json'))['data'][key]).decode()
def secret(name,kind,**values):
    apply(resource('Secret',name,type=kind,data={k:base64.b64encode(v.encode()).decode() for k,v in values.items()}))
def connector(tool,url,user=None,password=None):
    name='java-'+tool
    auth='basicAuth' if user else ('tokenAuth' if tool=='sonarqube' else 'bearerTokenAuth')
    if user:
        secret(name,'kubernetes.io/basic-auth',username=user,password=password)
    else:
        secret(name,'connectors.cpaas.io/bearer-token',token=password)
    spec=dict(connectorClassName=tool,address=url,auth=dict(name=auth,secretRef=dict(name=name,namespace=NS)))
    if tool=='git':spec['auth']['params']=[dict(name='repository',value='root/java-board.git')]
    if tool=='maven':spec['params']=[dict(name='useAsMirror',value='true')]
    apply(resource('Connector',name,'connectors.alauda.io/v1alpha1',spec=spec))
def client(url,password):
    session=requests.Session()
    session.auth=('admin',password)
    def call(method,path,expected=(200,201,204),**kw):
        result=session.request(method,url+path,timeout=30,**kw)
        if result.status_code not in expected: raise RuntimeError((path,result.status_code))
        return result
    return call
def sonar(url):
    call=client(url,read('sonarqube-root-password'))
    langs=call('GET','/api/languages/list').json()['languages']
    print('languages',[x['key'] for x in langs])
    assert any(x['key']=='java' for x in langs)
    if not call('GET','/api/projects/search?projects=java-board').json()['components']:
        call('POST','/api/projects/create',data=dict(project='java-board',name='Java Board',mainBranch='main'))
    token=call('POST','/api/user_tokens/generate',data=dict(name='demo-'+secrets.token_hex(4),type='PROJECT_ANALYSIS_TOKEN',projectKey='java-board')).json()['token']
    connector('sonarqube',url,password=token)
def nexus(url):
    call=client(url,read('nexus-password'))
    path='/service/rest/v1/security/users'
    user='java-build'
    password=secrets.token_urlsafe(24)
    if not call('GET',path+'?userId='+user).json():
        call('POST',path,json=dict(userId=user,firstName='Java',lastName='Build',emailAddress='build@example.invalid',password=password,status='active',roles=['nx-anonymous']))
    else:password=read('java-maven')
    connector('maven',url+'/repository/maven-public/',user,password)
def registry(url):
    call=client(url+'/api/v2.0',read('harbor-password','HARBOR_ADMIN_PASSWORD'))
    if not call('GET','/projects?name=java-board').json():
        call('POST','/projects',json=dict(project_name='java-board',metadata={'public':'false'}))
    for mode in ('pull','push'):
        actions=['pull'] if mode=='pull' else ['pull','push']
        permissions=[dict(kind='project',namespace='java-board',access=[dict(resource='repository',action=a) for a in actions])]
        robot=call('POST','/robots',json=dict(name=mode+'-'+secrets.token_hex(3),level='project',duration=30,permissions=permissions)).json()
        user,password=robot['name'],robot['secret']
        if mode=='push':connector('harbor',url,user,password)
        else:
            auth=base64.b64encode((user+':'+password).encode()).decode()
            secret('java-pull','kubernetes.io/dockerconfigjson',**{'.dockerconfigjson':json.dumps({'auths':{url.split('//')[1]:{'auth':auth}}})})
def release():
    for name in ['java-ci','java-release']:
        apply(resource('ServiceAccount',name))
    api='rbac.authorization.k8s.io/v1'
    rules=[dict(apiGroups=['apps'],resources=['deployments','deployments/scale'],resourceNames=['java-board'],verbs=['get','patch','update','watch','list'])]
    apply(resource('Role','java-release',api,rules=rules))
    apply(resource('RoleBinding','java-release',api,roleRef=dict(apiGroup='rbac.authorization.k8s.io',kind='Role',name='java-release'),subjects=[dict(kind='ServiceAccount',name='java-release',namespace=NS)]))
    token=kub('create','token','java-release','--duration=24h').decode().strip()
    connector('k8s','https://kubernetes.default.svc',password=token)
if __name__=='__main__':
    for arg in sys.argv[1:]:
        name,_,url=arg.partition('=')
        if name=='release':release()
        else:{'sonar':sonar,'nexus':nexus,'registry':registry}[name](url)
        print(name,'configured')
