import connect
from gitlab import gitlab
import datetime,json

def publish(url,files):
    api=gitlab(url)
    project=api('GET','/projects/root%2Fjava-catalog')
    if not project:
        project=api('POST','/projects',name='java-catalog',visibility='private',default_branch='main')
    path='/projects/'+str(project['id'])
    if project['empty_repo']:
        actions=[dict(action='create',file_path=f,content=v) for f,v in files.items()]
        print(api('POST',path+'/repository/commits',branch='main',commit_message='Java delivery catalog 1.0',actions=actions)['id'])
    previous=connect.NS
    try:
        connect.NS='artifacthub-shim-system'
        return install_source(api,path,url)
    finally:
        connect.NS=previous

def install_source(api,path,url):
    name="java-catalog"
    if not connect.kub('get','secret',name,'-o','name','--ignore-not-found'):
        expiry=(datetime.date.today()+datetime.timedelta(days=30)).isoformat()
        deploy=api('POST',path+'/deploy_tokens',name='hub-read',scopes=['read_repository'],expires_at=expiry)
        connect.secret(name,'Opaque',username=deploy['username'],password=deploy['token'])
    repos=[dict(name='java-'+kind+'s',kind=kind,path=kind) for kind in ['task','pipeline']]
    source=dict(url=url+'/root/java-catalog.git',revision='main',credentialRef=dict(name=name),repositories=repos)
    cm=connect.resource('ConfigMap',name,data={'repository.yaml':json.dumps(dict(gitRepositories=[source]))})
    cm['metadata']['labels']={'artifacthub-shim.alauda.io/repository':'true'}
    cm['metadata']['annotations']={'artifacthub-shim.alauda.io/repository-visible-namespaces':'acp-java'}
    connect.apply(cm)


if __name__=='__main__':
    import sys
    from catalog import catalog,hub_ref
    from pipeline import manifests
    registry,git,harbor,node=sys.argv[1:]
    pipeline,run=manifests(registry,git,harbor,node,'main')
    publish(git,catalog(pipeline,run))
    run['metadata']['generateName']='java-hub-'
    run['spec']['pipelineRef']=hub_ref('pipeline','java-board','1.0')
    print(json.dumps(run,ensure_ascii=False))
