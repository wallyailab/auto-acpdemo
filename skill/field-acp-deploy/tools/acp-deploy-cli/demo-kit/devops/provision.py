"""Runs with services/database.py on the management node. No plaintext credentials returned."""
import requests
import yaml


def wait_until(check, label):
    for _ in range(240):
        try:
            if check():
                return
        except requests.RequestException:
            pass
        time.sleep(5)
    raise TimeoutError(label)


def database(name):
    obj = next(o for o in instances('topolvm') if o['metadata']['name']==name)
    if name != 'demo-pg':
        password(name+'-auth',['password'])
    create(obj)
    wait_until(lambda: ready(get(obj['kind'],name)), name)


def service(app, cfg):
    if app != 'nexus':
        wait_until(lambda: connections([app]), 'credentials '+app)
        bind({app:cfg}, connections([app]))
    key, fields = {
        'sonarqube':('sonarqube-root-password',['password','admin-password','adminPassword']),
        'nexus':('nexus-password',['password']),
        'gitlab':('gitlab-root-password',['password']),
        'harbor':('harbor-password',['HARBOR_ADMIN_PASSWORD'])}[app]
    password(key,fields)
    if app=='gitlab':
        secret('gitlab-object-store',dict(connection='provider: Local'))
    if app=='harbor':
        for claim, size in [('harbor-registry','8Gi'),('harbor-jobservice','2Gi')]:
            if not get('pvc',claim):
                create(dict(apiVersion='v1',kind='PersistentVolumeClaim',metadata=dict(name=claim),
                            spec=dict(accessModes=['ReadWriteOnce'],storageClassName='topolvm',
                                      resources=dict(requests=dict(storage=size)))))
    kind=cfg['kind'].lower()+'.operator.alaudadevops.io'
    live=get(kind, app)
    if live:
        if app=='nexus':
            actual=live['spec']['helmValues']
            desired=cfg['spec']['helmValues']
            if (actual['statefulset']['nodeSelector']!=desired['statefulset']['nodeSelector']
                or actual['service']['nexus']['nodePort']!=desired['service']['nexus']['nodePort']
                or live['spec'].get('externalURL')):
                raise RuntimeError('工具地址冲突 nexus')
        elif live['spec'].get('externalURL')!=cfg['spec'].get('externalURL'):
            raise RuntimeError('工具地址冲突 '+app)
    else:
        kubectl('create','-f','-','-o','json',body=cfg)
    url=('http://'+cfg['spec']['helmValues']['statefulset']['nodeSelector']['kubernetes.io/hostname']+':30081' if app=='nexus' else cfg['spec']['externalURL'])
    def healthy():
        path={'nexus':'/service/rest/v1/status','gitlab':'/-/readiness',
              'harbor':'/api/v2.0/health','sonarqube':'/api/system/status'}[app]
        response=requests.get(url+path,timeout=5,allow_redirects=False)
        if response.status_code!=200:
            return False
        if app == 'gitlab':
            # The web endpoint can be ready before Gitaly can create repositories.
            gitaly = get('statefulset', 'gitlab-gitaly')
            return (gitaly.get('status', {}).get('readyReplicas', 0) > 0 and
                    gitaly['status']['readyReplicas'] == gitaly['spec']['replicas'])
        if app in ('sonarqube','harbor'):
            return response.json().get('status')==('UP' if app=='sonarqube' else 'healthy')
        return True
    wait_until(healthy,app)


def plugin(name,version):
    labels={'cpaas.io/cluster-name':'global','cpaas.io/module-type':'plugin','cpaas.io/module-name':name}
    selector=','.join(k+'='+v for k,v in labels.items() if k!='cpaas.io/module-type')
    def info():
        items=kubectl('get','moduleinfo','-l',selector,'-o','json')['items']
        if len(items)>1 or (items and items[0]['spec']['version']!=version):
            raise RuntimeError('ModuleInfo 冲突 '+name)
        return items[0] if items else {}
    if not info():
        def available():
            return any(c['version']==version for r in get('moduleplugin',name).get('spec',{}).get('appReleases',[])
                       for c in r['chartVersions'])
        wait_until(available,name)
        doc=dict(apiVersion='cluster.alauda.io/v1alpha1',kind='ModuleInfo',
                 metadata=dict(name='global-'+name,labels=labels,annotations={'cpaas.io/module-name':name}),
                 spec=dict(version=version,config={}))
        for attempt in range(4):
            try:
                kubectl('create','-f','-','-o','json',body=doc)
                break
            except RuntimeError:
                if info():
                    break
                if attempt==3:
                    raise
                time.sleep(5)
    wait_until(lambda: ready(info()),name)


def configure_operator(name):
    if name=='connectors-operator':
        configs=kubectl('get','connectorsconfig','-A','-o','json')['items']
        if not configs:
            doc=dict(apiVersion='operator.connectors.alauda.io/v1alpha1',kind='ConnectorsConfig',
                     metadata=dict(name='connectors-config',namespace='connectors-operator'),spec={})
            subprocess.run(['kubectl','create','-f','-'],input=json.dumps(doc).encode(),check=True)
        wait_until(lambda: any(ready(o) for o in kubectl('get','connectorsconfig','-A','-o','json')['items']),
                   'ConnectorsConfig')
        wait_until(lambda: all(get('connectorclass',k) for k in ['maven','k8s','sonarqube','git','harbor']),name)
    if name=='tektoncd-operator':
        config=get('tektonconfig','config')
        if not config:
            doc=dict(apiVersion='operator.tekton.dev/v1alpha1',kind='TektonConfig',metadata=dict(name='config'),
                     spec=dict(profile='all',targetNamespace='tekton-pipelines',pipeline=dict(coschedule='disabled')))
            kubectl('create','-f','-','-o','json',body=doc)
        elif config['spec'].get('pipeline',{}).get('coschedule')!='disabled':
            # The source claim and Maven cache are separate RWO volumes.
            for kind in ('pipelines','pipelineruns','taskruns'):
                for obj in kubectl('get',kind+'.tekton.dev','-A','-o','json')['items']:
                    meta=obj['metadata']
                    if (meta['namespace']!='acp-java' or
                        (kind=='pipelines' and meta['name']!='java-board') or
                        (kind!='pipelines' and not obj.get('status',{}).get('completionTime'))):
                        raise RuntimeError('共享或正在执行任务的集群，保留现有 Tekton coschedule 配置')
            patch=dict(metadata=dict(resourceVersion=config['metadata']['resourceVersion']),
                       spec=dict(pipeline=dict(coschedule='disabled')))
            kubectl('patch','tektonconfig','config','--type=merge','-p',json.dumps(patch),'-o','json')
        wait_until(lambda: ready(get('tektonconfig','config')),name)


if __name__=='__main__':
    action, *args=json.load(sys.stdin)
    {'database':database,'service':service,'plugin':plugin,'configure':configure_operator}[action](*args)
