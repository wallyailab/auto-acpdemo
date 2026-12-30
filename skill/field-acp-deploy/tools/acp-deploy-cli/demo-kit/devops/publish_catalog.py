import connect
from catalog_sync import sync_tree
from gitlab import gitlab
import datetime,json

def publish(url,files,previous=None):
    api=gitlab(url)
    project=api('GET','/projects/root%2Fjava-catalog')
    if not project:
        project=api('POST','/projects',name='java-catalog',visibility='private',default_branch='main')
    path='/projects/'+str(project['id'])
    proof=sync_tree(api,path,files,project['empty_repo'],previous or {})
    if previous and previous.get('commit')==proof['commit']:
        proof['previousVersion']=previous.get('configVersion')
    previous=connect.NS
    try:
        connect.NS='artifacthub-shim-system'
        install_source(api,path,url,proof)
        return proof
    finally:
        connect.NS=previous

def install_source(api,path,url,proof):
    name="java-catalog"
    if not connect.kub('get','secret',name,'-o','name','--ignore-not-found'):
        expiry=(datetime.date.today()+datetime.timedelta(days=30)).isoformat()
        deploy=api('POST',path+'/deploy_tokens',name='hub-read',scopes=['read_repository'],expires_at=expiry)
        connect.secret(name,'Opaque',username=deploy['username'],password=deploy['token'])
    repos=[dict(name='java-'+kind+'s',kind=kind,path=kind) for kind in ['task','pipeline']]
    source=dict(url=url+'/root/java-catalog.git',revision=proof['commit'],credentialRef=dict(name=name),repositories=repos)
    cm=connect.resource('ConfigMap',name,data={'repository.yaml':json.dumps(dict(gitRepositories=[source]))})
    cm['metadata']['labels']={'artifacthub-shim.alauda.io/repository':'true'}
    cm['metadata']['annotations']={'artifacthub-shim.alauda.io/repository-visible-namespaces':'acp-java'}
    def live():
        raw=connect.kub('get','configmap',name,'--ignore-not-found','-o','json')
        return json.loads(raw) if raw else {}
    desired=cm['data']
    old=live()
    if old and old.get('data')!=desired:
        old_source=json.loads(old['data']['repository.yaml'])['gitRepositories'][0]
        if old_source.get('url')!=source['url'] or old_source.get('credentialRef')!=source['credentialRef']:
            raise RuntimeError('拒绝替换其他来源的目录')
    def events(uid):
        items=json.loads(connect.kub('get','events','--field-selector',
            'involvedObject.name=java-catalog,reason=RepositorySourceReady','-o','json'))['items']
        return {e['metadata']['resourceVersion']:e['message'] for e in items
                if e['involvedObject'].get('uid')==uid}
    old_uid=old.get('metadata',{}).get('uid')
    before=events(old_uid) if old_uid else {}
    if old and old.get('data')==desired and proof.get('previousVersion')==old['metadata']['resourceVersion']:
        proof.update(uid=old_uid,configVersion=old['metadata']['resourceVersion'])
        return
    import secrets
    cm['metadata']['annotations']['demo.acp/sync']=secrets.token_hex(12)
    connect.apply(cm)
    current=live()
    uid=current['metadata']['uid']
    if current['data']!=desired:
        raise RuntimeError('目录未指向预期提交')
    proof['uid']=uid
    proof['configVersion']=current['metadata']['resourceVersion']
    import time
    for _ in range(60):
        fresh=' '.join(msg for key,msg in events(uid).items() if key not in before)
        if 'java-tasks' in fresh and 'java-pipelines' in fresh:
            latest=live()
            if latest['metadata']['resourceVersion']==proof['configVersion'] and latest['data']==desired:
                return
            raise RuntimeError('目录配置发生变化')
        time.sleep(5)
    raise TimeoutError('等待当前提交的目录同步事件超时')


if __name__=='__main__':
    import sys
    from catalog import catalog,hub_ref
    from pipeline import resources
    registry,git,harbor,node=sys.argv[1:]
    tasks,pipeline,run=resources(registry,git,harbor,node,'main',external=not registry.endswith(':11443'))
    publish(git,catalog(pipeline,run,tasks))
    run['metadata']['generateName']='java-hub-'
    run['spec']['pipelineRef']=hub_ref('pipeline','java-board','1.0')
    print(json.dumps(run,ensure_ascii=False))
