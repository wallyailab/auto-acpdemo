"""Bootstrap dedicated service identities on the workload master."""
import json,base64,secrets,subprocess as sp,urllib.request as u,urllib.parse as p,urllib.error as e
ns='acp-demo-workloads'
k=['kubectl','-n',ns]
def exists(name):return bool(sp.check_output(k+['get','secret',name,'--ignore-not-found','-o','name']))
def save(name,data,t='Opaque'):
    obj=dict(apiVersion='v1',kind='Secret',metadata=dict(name=name,namespace=ns),type=t,stringData=data)
    sp.run(k+['create','-f','-'],input=json.dumps(obj).encode(),check=True)
def api(addr,secret,path,data=None,key='password',form=False):
    pwd=base64.b64decode(json.loads(sp.check_output(k+['get','secret',secret,'-o','json']))['data'][key])
    h={'Authorization':'Basic '+base64.b64encode(b'admin:'+pwd).decode(),'Content-Type':'application/x-www-form-urlencoded' if form else 'application/json'}
    body=None if data is None else (p.urlencode(data) if form else json.dumps(data)).encode()
    with u.urlopen(u.Request('http://'+addr+path,body,headers=h),timeout=20) as r:
        raw=r.read()
        return json.loads(raw) if raw else {}
def bootstrap():
    if not exists('delivery-git'):
        ruby="""user=User.find_by_username('root')
project=Project.find_by_full_path('root/acp-demo')
res=Projects::DeployTokens::CreateService.new(project,user,{name:'delivery-reader',read_repository:true,expires_at:2.days.from_now.to_date.iso8601}).execute
t=res[:deploy_token]
abort 'deploy token creation failed' unless t && t.persisted?
puts JSON.generate({username:t.username,password:t.token,branch:project.default_branch})
"""
        result=sp.check_output(k+['exec','-i','deploy/gitlab-webservice-default','-c','webservice','--','sh','-c','cd /srv/gitlab && bin/rails runner -'],input=ruby.encode())
        save('delivery-git',json.loads(result.splitlines()[-1]))
    if not exists('delivery-sonar'):
        r=api('__A__:30090','sonarqube-root-password','/api/user_tokens/generate',dict(name='delivery-'+secrets.token_hex(4),type='PROJECT_ANALYSIS_TOKEN',projectKey='acp-demo'),form=True)
        save('delivery-sonar',dict(token=r['token']))
    if not exists('delivery-nexus'):
        def nexus(path,body):return api('__A__:30081','nexus-password','/service/rest/v1/security/'+path,body)
        role='delivery-'+secrets.token_hex(4)
        nexus('roles',dict(id=role,name=role,description='ACP demo publish releases',privileges=['nx-repository-view-maven2-maven-releases-'+x for x in ['read','browse','add','edit']],roles=[]))
        pwd=secrets.token_hex(18)+'aZ9!'
        nexus('users',dict(userId=role,firstName='Demo',lastName='Publisher',emailAddress='demo@example.invalid',password=pwd,status='active',roles=[role]))
        save('delivery-nexus',dict(username=role,password=pwd))
    for name,actions in [('delivery-push',['pull','push']),('delivery-pull',['pull'])]:
        if exists(name):continue
        host='__B__:30082'
        data=dict(name=name+'-'+secrets.token_hex(3),description='ACP delivery',duration=2,level='project',permissions=[dict(kind='project',namespace='acp-demo',access=[dict(resource='repository',action=a) for a in actions])])
        r=api(host,'harbor-password','/api/v2.0/robots',data,key='HARBOR_ADMIN_PASSWORD')
        auth=base64.b64encode((r['name']+':'+r['secret']).encode()).decode()
        save(name,{'.dockerconfigjson':json.dumps(dict(auths={host:dict(auth=auth)}))},'kubernetes.io/dockerconfigjson')
bootstrap()
