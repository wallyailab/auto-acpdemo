"""Run independent demo branches against a verified Global job."""
import fcntl
from functools import partial
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time
import yaml

HERE=Path(__file__).resolve().parent
KIT=HERE.parent
CLI=KIT.parent
sys.path.insert(0,str(KIT))
sys.path.insert(0,str(CLI))
sys.path.insert(0,str(CLI/'series/4.5'))
from batches import transport
from run_progress import read, write, begin_attempt, current, now
from scheduler import execute
from devops.pipeline import resources, run_template
from devops.workflow import graph, APPS, TOOLS
from devops.extensions import Extensions
from devops.catalog import catalog


def source(*parts):
    code=''
    for part in parts:
        body=(HERE/(part+'.py')).read_text().split('if __name__')[0]
        code+='\n'.join(line for line in body.splitlines() if not line.startswith(('from connect import','from gitlab import')))+'\n'
    return code


def remote_source():
    return source('connect','gitlab','triggers','hook','schedule')


def heavy_limit(summary):
    usage=[int(v) for v in re.findall(r"(?m)^\s*(?:cpu|memory)\s+\S+\s+\((\d+)%\)",summary)]
    peak=max(usage,default=100)
    return 1 if peak>=95 else 2 if peak>=85 else 4


def run_container(run, managed):
    cmd=[sys.executable,'-u',str(KIT/'container/quick_demo.py'),
         'status' if managed else 'deploy','--run-id',run]
    if managed:
        status=json.loads(subprocess.check_output(cmd,cwd=CLI,text=True))
        if status.get('acceptance')!='PASS':
            raise RuntimeError('已由任务管理器接管，容器验收未通过')
    else:
        folder=CLI/'submissions'/run
        env=dict(os.environ,ACP_DEMO_ATTEMPT=read(folder/'current-attempt.json').get('id',''))
        subprocess.run(cmd+['--yes'],cwd=CLI,check=True,env=env)
    receipt=read(CLI/'submissions'/run/'acceptance.json')
    if receipt.get('run')!=run or receipt.get('status')!='PASS' or not receipt.get('url'):
        raise RuntimeError('容器验收记录不完整')
    if managed:
        folder=CLI/'submissions'/run
        fresh=dict(receipt,attemptId=read(folder/'current-attempt.json').get('id'),reverified=now())
        write(folder/'web-ready.json',dict(fresh,finished=now()))
    if not managed and receipt.get("attemptId")!=read(folder/"current-attempt.json").get("id"):
        raise RuntimeError("容器验收批次不匹配")
    print('容器 Demo 已就绪',receipt['url'],flush=True)
    return receipt['url']


class Cluster:
    def __init__(self,run,folder,container):
        self.run,self.folder,self.container=run,folder,container
        self.attempt=read(folder/"current-attempt.json").get("id")
        job=CLI/'global-orchestrator/jobs'/run
        self.values=yaml.safe_load((job/f'global-values-{run}.yaml').read_text())
        self.master=self.values['installerHost']['ip']
        rows=read(job/'instances-state.json')['instances']
        self.workers=sorted(r['privateIP'] for r in rows if r['instanceName'].startswith('global-worker'))
        if ([r['privateIP'] for r in rows if r['instanceName'].startswith('global-master')]!=[self.master]
                or len(self.workers)!=4 or len(set(self.workers+[self.master]))!=5):
            raise RuntimeError('Global 节点台账不匹配')
        for ip in self.workers+[self.master]:
            ipaddress.IPv4Address(ip)
        a,b,c,d=self.workers
        self.version=yaml.safe_load((job/'spec.yaml').read_text())['acpVersion'].lstrip('v')
        if self.version.startswith('4.5.'):
            from registry45 import external
            self.registry,self.auth=external(job,self.values,rows)
        else:
            self.registry=self.master+':11443'
        self.git='http://'+c+':30083'
        self.harbor=b+':30082'
        self.nexus='http://'+a+':30081'
        self.sonar='http://'+a+':30090'
        self.tasks,self.pipeline,self.runobj=resources(self.registry,self.git,self.harbor,d,'main',
                                                      external=self.version.startswith('4.5.'))
        self.ext=Extensions(self)
        self.next_probe=0

    def capacity(self):
        if time.monotonic()>=self.next_probe:
            try:
                self.limit=heavy_limit(self.ssh("kubectl describe nodes | grep -E '^[[:space:]]+(cpu|memory)[[:space:]]+' || true"))
            except subprocess.SubprocessError:
                self.limit=1
            self.next_probe=time.monotonic()+45
        return self.limit

    def ssh(self,cmd,payload='',host=None):
        args=['ssh','-o','BatchMode=yes','-o','ConnectTimeout=20','-i',
              str(Path(self.values.get('ssh',{}).get('keyFile') or '~/.ssh/id_rsa').expanduser()),
              'root@'+(host or self.master),cmd]
        return subprocess.check_output(args,input=payload,text=True,timeout=2100).strip()

    def python(self,code,payload):
        return self.ssh('python3 -c '+shlex.quote(code),json.dumps(payload))

    def provision(self,*args):
        self.python(source('services/database')+(HERE/'provision.py').read_text(),args)

    def project(self):
        if set(self.ssh('kubectl get nodes -o name | cut -d/ -f2').split())!=set([self.master,*self.workers]):
            raise RuntimeError('集群节点与台账不匹配')
        doc=yaml.safe_load((KIT/'templates/project.yaml').read_text())
        doc['spec']['clusters'][0]['name']='global'
        self.ensure(doc,'project.auth.alauda.io')

    def ensure(self,doc,kind):
        cmd='kubectl get '+kind+' '+doc['metadata']['name']+' --ignore-not-found -o json'
        current=self.ssh(cmd)
        if not current:
            self.ssh('kubectl create -f -',json.dumps(doc))
            return
        obj=json.loads(current)
        if kind=='namespace':
            ok=obj['metadata'].get('labels',{}).get('cpaas.io/project')=='acp-demo-project'
        else:
            ok=any(i['name']=='global' for i in obj['spec']['clusters'])
        if not ok:
            raise RuntimeError('现有项目或命名空间归属不匹配')

    def workspace(self):
        doc=yaml.safe_load((KIT/'templates/namespace.yaml').read_text())
        doc['metadata']['name']='acp-java'
        self.ensure(doc,'namespace')

    def storage(self):
        if not self.container and not self.ssh('kubectl get sc topolvm --ignore-not-found -o name'):
            for step in [('operators','topolvm-operator'),('storage',),('default',)]:
                subprocess.run([sys.executable,str(KIT/'container/global-demo.py'),self.run,*step],
                               cwd=CLI,env=dict(os.environ,ACP_JAVA_STORAGE_ONLY='1'),check=True)
        # Verify live state even on resume. A network-only failure must not cancel Java.
        deadline=time.monotonic()+1800
        probe="""kubectl get storageclass topolvm --request-timeout=5s -o jsonpath='{.provisioner}' | grep -qx topolvm.cybozu.com &&
kubectl -n nativestor-system wait --for=condition=Ready storagecluster/topolvm --timeout=2s --request-timeout=5s"""
        while time.monotonic()<deadline:
            try:
                self.ssh(probe)
                write(self.folder/"storage-verified.json",dict(run=self.run,attemptId=self.attempt,status="PASS",finished=now()))
                return
            except subprocess.CalledProcessError:
                if not self.container:
                    raise
            signal=current(self.folder,self.folder/"storage-state.json")
            state=current(self.folder,self.folder/"acceptance.json")
            module=current(self.folder,self.folder/"module-status.json")
            failed=module.get("steps",{}).get("container.verify",{}).get("status") in ("FAILED","BLOCKED")
            # The container branch retries its failed suffix once. Wait for the
            # scheduler's final verdict while that same attempt is still active.
            retrying=module.get("steps",{}).get("container.verify",{}).get("status")=="RUNNING"
            if failed or (not retrying and (signal.get("status")=="FAILED" or state.get("status")=="BLOCKED")):
                raise RuntimeError("本轮存储未就绪且安装已终止，停止等待")
            for _ in range(5):
                time.sleep(1)
                if current(self.folder,self.folder/"storage-state.json")!=signal:
                    break
        raise TimeoutError("等待 TopoLVM 超时")

    def service(self,app):
        spec=(HERE/'services'/(app+'.yaml')).read_text()
        for label,host in zip('ABC',self.workers):
            spec=spec.replace('__'+label+'__',host)
        index,uid,dirs={'nexus':(0,200,['nexus']),'sonarqube':(0,1000,['sonarqube','sonarqube/data','sonarqube/logs',
                       'sonarqube/temp','sonarqube/extensions','sonarqube/extensions/plugins','sonarqube/extensions/jdbc-driver']),
                       'gitlab':(2,1000,['gitlab']),'harbor':(1,10000,['harbor/registry','harbor/trivy','harbor/jobservice'])}[app]
        self.ssh('set -e; '+ '; '.join(f'test -d /srv/acp-java/{d} || install -d -m 770 -o {uid} -g {uid} /srv/acp-java/{d}' for d in dirs),
                 host=self.workers[index])
        self.provision('service',app,yaml.safe_load(spec))

    def analyzer(self):
        code=source('connect')+"""
url=json.load(sys.stdin)
call=client(url,read('sonarqube-root-password'))
import time
for attempt in range(37):
    response=call('GET','/api/languages/list',expected=(200,401,503))
    if response.status_code==200:
        print('yes' if any(x['key']=='java' for x in response.json()['languages']) else 'no')
        break
    if attempt==36:raise RuntimeError('SonarQube authentication not ready')
    time.sleep(5)
"""
        if self.python(code,self.sonar)=='yes':
            return
        self.ssh('bash -s -- '+self.nexus,(HERE/'analyzer.sh').read_text(),self.workers[0])
        self.ssh('kubectl -n acp-java rollout restart deploy/sonarqube-sonarqube && kubectl -n acp-java rollout status deploy/sonarqube-sonarqube --timeout=900s')
        if self.python(code,self.sonar)!='yes':
            raise RuntimeError('Java 分析器未加载')

    def connector(self,tool):
        files={}
        if tool=='git':
            root=HERE/'java'
            files={str(f.relative_to(root)):f.read_text() for f in root.rglob('*')
                   if f.is_file() and 'target' not in f.parts and '.git' not in f.parts and f.suffix in ('','.xml','.java','.html')}
        self.python(remote_source()+"""
tool,git,harbor,maven,scan,files=json.load(sys.stdin)
name='java-'+tool
if tool=='k8s':
    release()
elif not kub('get','connector',name,'--ignore-not-found','-o','name'):
    if tool=='git':seed(git,files)
    if tool=='harbor':registry('http://'+harbor)
    if tool=='maven':nexus(maven)
    if tool=='sonarqube':sonar(scan)
kub('wait','--for=condition=Ready','connector/'+name,'--timeout=300s')
""",[tool,self.git,self.harbor,self.nexus,self.sonar,files])

    def registry_hosts(self):
        for node in [self.master,*self.workers]:
            self.ssh('bash -s -- '+self.harbor,(HERE/'registry.sh').read_text(),node)

    def publish(self):
        code=source('connect','gitlab')+'\nimport sys\nconnect=sys.modules[__name__]\n'
        code+=source('catalog_sync','publish_catalog').replace('import connect\n','').replace('from catalog_sync import sync_tree','')
        path=self.folder/'catalog-proof.json'
        output=self.python(code+'\nprint(json.dumps(publish(*json.load(sys.stdin))))',
                           [self.git,catalog(self.pipeline,self.runobj,self.tasks),read(path)])
        proof=json.loads(output.splitlines()[-1])
        write(path,dict(proof,attemptId=self.attempt,run=self.run))

    def deliver(self):
        revision=self.python(remote_source()+"""
git,registry_url,tasks,pipeline,manual=json.load(sys.stdin)
api=gitlab(git)
project=api('GET','/projects/root%2Fjava-board')['id']
if not kub('get','pvc','maven-cache','--ignore-not-found','-o','name'):
    apply(resource('PersistentVolumeClaim','maven-cache',spec=dict(accessModes=['ReadWriteOnce'],storageClassName='topolvm',resources=dict(requests=dict(storage='2Gi')))))
for task in tasks:
    name=task['metadata']['name']
    raw=kub('get','tasks.tekton.dev',name,'--ignore-not-found','-o','json')
    if raw and json.loads(raw)['metadata'].get('labels',{}).get('demo.acp/pipeline')!='java-board':
        raise RuntimeError('保留已有非 Demo Task '+name)
for task in tasks:
    kub('apply','-f','-',obj=task)
kub('apply','-f','-',obj=pipeline)
# Preserve user edits when the same demo is resumed.
if not kub('get','triggertemplates.triggers.tekton.dev',manual['metadata']['name'],'--ignore-not-found','-o','name'):
    kub('create','-f','-',obj=manual)
print(api('GET','/projects/'+str(project)+'/repository/branches/main')['commit']['id'])
""",[self.git,self.registry,self.tasks,self.pipeline,run_template(self.pipeline,self.runobj)]).splitlines()[-1]
        if not re.fullmatch('[a-f0-9]{40}',revision):
            raise ValueError('Git 提交号异常')
        from devops.verification import check, fingerprint
        key=fingerprint([self.run,revision,self.tasks,self.pipeline,self.runobj])
        labels={}
        for mode in ('webhook','schedule'):
            history=self.folder/'builds'/(key+'-'+mode+'.json')
            prior=read(history)
            if prior.get('status')=='FAILED':
                history.rename(history.with_name(history.stem+'-'+prior['token']+'.failed.json'))
                prior={}
            labels[mode]={'demo.acp/build':key,'demo.acp/check':prior.get('token') or fingerprint([key,mode,self.attempt])}
        self.python(remote_source()+"""
git,registry_url,run,labels=json.load(sys.stdin)
api=gitlab(git)
project=api('GET','/projects/root%2Fjava-board')['id']
run['metadata']['labels']=labels['webhook']
configure(run,project)
hook(api,project)
run['metadata']['labels']=labels['schedule']
schedule(run,registry_url)
""",[self.git,self.registry,self.runobj,labels])
        if not self.ssh('kubectl -n acp-java get deploy java-board --ignore-not-found -o name'):
            self.ssh('kubectl create -f -',(HERE/'board.yaml').read_text().replace('__HARBOR__',self.harbor))
        url=check(self,revision,key)
        self.repair_preview()
        return url

    def repair_preview(self):
        from devops.preview import reconcile
        try:
            result=reconcile(self)
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
            result={'error':type(exc).__name__}
        write(self.folder/'task-preview.json',result)
        print('Task preview:',result,flush=True)


def actions(cluster, steps, managed):
    c=cluster
    operations={'workspace':c.workspace, 'inventory':c.ext.inventory, 'storage':c.storage,
                'postgres':partial(c.provision,'database','demo-pg'),
                'java.analyzer':c.analyzer,'registry':c.registry_hosts,
                'catalog':c.publish,'devops.delivery':c.deliver,
                'connectors':lambda: c.ssh('kubectl -n acp-java get connector '+' '.join('java-'+k for k in TOOLS))}
    if c.container:
        operations['container.verify']=partial(run_container,c.run,managed)
    for app in APPS:
        operations[app]=partial(c.service,app)
    for app in ('gitlab','harbor'):
        operations['redis.'+app]=partial(c.provision,'database','demo-'+app)
    for tool in TOOLS:
        operations['connector.'+tool]=partial(c.connector,tool)
    for key in steps:
        if key.startswith('ext.'):
            operations[key]=partial(c.ext.install,key[4:])
    return operations


def deploy(run, container=True, status=False, full=False):
    if not re.fullmatch('[a-z0-9-]+',run):
        raise ValueError('任务号无效')
    job=CLI/'global-orchestrator/jobs'/run
    spec=yaml.safe_load((job/'spec.yaml').read_text())
    if (spec.get('scenarioKey') or spec.get('scenario',{}).get('key'))!='quick-create-democluster' or spec['acpVersion'].lstrip('v') not in ('4.4.1','4.4.2','4.5.1', "4.5.2"):
        raise ValueError('仅支持 4.4.1、4.4.2、4.5.1 和 4.5.2 默认单集群任务')
    folder=CLI/'submissions'/run
    report=folder/'module-status.json'
    if status:
        print(json.dumps(read(report) or dict(run=run,status='NOT_RUN'),ensure_ascii=False,indent=2))
        return
    state=read(job/'job-state.json')
    stages=state.get('stages',{})
    phase=stages.get('deploy-demo',{}).get('status')
    in_job=(state['status']=='running' and phase=='running' and
            stages.get('collect-summary',{}).get('status')=='success' and
            [m for m in spec.get('demoModules',[]) if m in ('container','devops')]==(['container','devops'] if container else ['devops']))
    if not in_job and state['status']!='success':
        raise ValueError('平台尚未验收')
    os.umask(0o077)
    folder.mkdir(parents=True,exist_ok=True)
    with (folder/'modules.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        from acp_deploy_common.series_plan import preflight
        preflight(spec["acpVersion"],delivery=True)
        begin_attempt(folder)
        transport(folder)
        c=Cluster(run,folder,container)
        c.full=full or spec.get("devopsAcceptance")=="full"
        c.project()
        steps=graph(container,c.version)
        if c.full:
            steps["devops.delivery"].append("catalog")
        ops=actions(c,steps,phase=='success')
        def reconcile(name):
            # Re-read the cluster, never repeat a push or approve a different version.
            fresh=Extensions(c)
            fresh.inventory()
            fresh.install(name,reconcile=True)
        recover={k:partial(reconcile,k[4:]) for k in steps if k.startswith('ext.')}
        recover['inventory']=c.ext.inventory
        if container and in_job:
            def resume_container():
                receipt=read(folder/'acceptance.json')
                if receipt.get('attemptId')!=c.attempt or receipt.get('run')!=run or receipt.get('status')!='BLOCKED':
                    raise RuntimeError('无法确认容器任务归属或状态')
                return run_container(run,False)
            recover['container.verify']=resume_container
        execute(steps,ops,report,run,workers=6,capacity=c.capacity,recover=recover)


if __name__=='__main__':
    deploy(sys.argv[2], '--devops-only' not in sys.argv, sys.argv[1]=='status','--full-acceptance' in sys.argv)
