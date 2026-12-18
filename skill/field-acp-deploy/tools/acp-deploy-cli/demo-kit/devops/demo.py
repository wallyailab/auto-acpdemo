"""ACP 4.4.2 quick-create-acp companion. Run with --help."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import argparse,hashlib,ipaddress,json,os,re,shlex,shutil,subprocess as sp,sys,time,yaml
from pathlib import Path
import handoff
from container import workload_tasks
from devops.workflow import graph, NETWORK
from threading import Lock
from run_progress import exclusive
from scheduler import execute
from batches import parallel
from concurrent.futures import ThreadPoolExecutor
kit=Path(__file__).resolve().parent
base=kit.parents[1]
root=base.parents[3]
cache=root/'work/demo-cache'
ns='acp-demo-workloads'
py=sys.executable
os.umask(0o077)
def read(p):return json.loads(p.read_text())
def check(cond,message):
    if not cond:raise ValueError(message)
def remote(ip,cmd,data=None,quiet=False):
    proc=sp.run(['ssh','-o','ConnectTimeout=12','-o','BatchMode=yes','-o','IdentitiesOnly=yes','-o','StrictHostKeyChecking=accept-new','-o','UserKnownHostsFile='+str(out/'hosts'),'-i',str(Path.home()/'.ssh/id_rsa'),'root@'+ip,cmd],input=data,stdout=sp.PIPE if quiet else None,check=True)
    return proc.stdout
def master(*args,**kw):return remote(ip['MASTER'],*args,**kw)
def call(*cmd,**kw):return sp.run(cmd,cwd=out,check=True,**kw)
def render(write=True):
    check(yaml.safe_load((job/'spec.yaml').read_text())['acpVersion']=='4.4.2','ACP version mismatch')
    rows=read(job/'instances-state.json')['instances']
    vals=[str(ipaddress.IPv4Address(i['privateIP'])) for name in ('global-master','workload-master','workload-worker') for i in rows if i['groupKey']==name and i['lifecycle']=='running']
    check(len(rows)==len(set(vals))==5 and [sum(i['groupKey']==r for i in rows) for r in ('global-master','workload-master','workload-worker')]==[1,1,3],'expected 1+1+3')
    ip.update(zip(['GLOBAL','MASTER','A','B','C'],vals))
    if args.vip:
        ip['VIP']=str(ipaddress.IPv4Address(args.vip))
        check(ip['VIP'] not in vals,'VIP conflicts with node')
    if not write:return
    out.mkdir(exist_ok=True,parents=True)
    (out/'sample').mkdir(exist_ok=True)
    sources = [kit.parent/'templates', kit.parent/'container/workload', kit/'templates']
    for f in (file for source in sources for file in sorted(source.iterdir())):
        if not f.is_file():continue
        t=f.read_text()
        if f.name=='exposure.yaml' and not args.vip:
            t=yaml.safe_dump_all(x for x in yaml.safe_load_all(t) if x['kind'] not in ['MetalLB','IPAddressPool','L2Advertisement'])
        for k,v in dict(ip,OUT=str(out),RUN=run).items():t=t.replace('__'+k+'__',v)
        check(not re.search(r'__[A-Z]+__',t),f.name)
        if f.suffix=='.yaml':list(yaml.safe_load_all(t))
        if f.suffix=='.py':compile(t,f.name,'exec')
        target=out/("env.yaml" if f.name=="environment.yaml" else f.name) if f.name!='delivery.py' else out/'sample'/f.name
        target.write_text(t)
    shutil.copyfile(out/'env.yaml',out/'env.offline.yaml')
    print(out,ip,flush=True)
def cached(name):
    f=cache/name
    check(f.is_file() and hashlib.sha256(f.read_bytes()).hexdigest()==read(kit.parent/'sha256.json')[name],'missing or invalid '+str(f))
    return f
def prepare():
    cached('python.jar')
    def node(k):
        host=ip[k]
        remote(host,'bash -s -- '+('master' if k=='MASTER' else 'worker'),(out/'disk.sh').read_bytes())
        if k=='MASTER':return
        remote(host,(out/'install-python.sh').read_text(),cached('python.jar').read_bytes())
    with ThreadPoolExecutor(3) as pool:list(pool.map(node,['MASTER','A','B','C']))
def inventory(full=True):
    from package_guard import expected_version, package_actions
    expected = check_packages()
    if not full:
        expected = {key: value for key,value in expected.items() if key not in NETWORK}
    def query(node, resource):
        return json.loads(remote(node, "kubectl get " + resource + " -o json", quiet=True))
    product = query(ip["GLOBAL"],"productbase base")
    modules = query(ip["GLOBAL"],"moduleinfo")["items"]
    actions = package_actions([n for n in expected if n != "application-services-core"], product,
                              modules,query(ip["MASTER"],"csv -A")["items"], "workload-1")
    actions.update(package_actions(["application-services-core"],product,modules,[], "global"))
    (out/"package-actions.json").write_text(json.dumps(actions, indent=2))
    vals = {}
    for f in sorted(out.glob('values-*.yaml')):
        values = yaml.safe_load(f.read_text())
        ext = values['extensions']
        item, = ext['plugins'] + ext['operators']
        name = item['name']
        if not full and name in NETWORK:continue
        vals[name] = expected[name]
        if actions[name] != "upload":
            item.update(packagePath="", push={"enabled":False})
            if ext["plugins"]:
                item["version"] = expected_version(name)
            elif name == "envoy-gateway-operator":
                item["startingCSV"] = name + "." + expected_version(name)
        else:
            item["packagePath"] = "/root/acp-extensions/" + vals[name]
        if ext['plugins'] and actions[name] == 'upload':
            item['version'] = vals[name].split('.amd64.')[-1][:-4]
        f.write_text(yaml.safe_dump(values))
    check(vals == expected, 'rendered packages differ from preflight')
    cmd=[py,'package-resolver/package_resolver.py','--manifest','../../references/acp-4.4.2-package-manifest.txt','--resolve','--output',str(out/'resolution.json')]
    for key, archive in vals.items():
        if actions[key]=="upload":cmd+=['--archive',archive]
    data=[]
    if "upload" in actions.values():
        sp.run(cmd,cwd=base,check=True,stdout=sp.DEVNULL)
        data=read(out/'resolution.json')['archives']
    locations = {x['archive']:[x['listingUrl'],x['url']] for x in data}
    (out/'package-paths.json').write_text(json.dumps(locations))
    return actions, vals


def installers(full):
    # Serialize archive staging and Violet writes on the shared Global host.
    # Each extension uses its own manifest, state file and readiness probes.
    upload_lock = Lock()
    prepared = {}
    def inspect():
        actions, vals = inventory(full)
        if set(vals) != {n[4:] for n in graph(full) if n.startswith("ext.")}:
            raise ValueError("扩展与部署计划不匹配")
        prepared.update(actions=actions, vals=vals)

    def install(name):
        action = prepared["actions"][name]
        if name == "metallb-operator" or action == "installed":
            return
        if action == "upload":
            with upload_lock:
                for step in ("stage", "push"):
                    call(py, "run_extension.py", name, step)
                archive = shlex.quote("/root/acp-extensions/" + prepared["vals"][name])
                remote(ip["GLOBAL"], "rm -f -- " + archive)
                from devops.workflow import TOOLS
                if name in TOOLS:
                    items = [x for x in read(out/"bundles.json")["items"]
                             if x["metadata"]["labels"]["cpaas.io/operator"] == name]
                    check(len(items) == 2, name)
                    master("python3 -c " + shlex.quote((out/"bind.py").read_text()), json.dumps(dict(items=items)).encode())
        for phase in ("apply", "wait", "verify"):
            call(py, "run_extension.py", name, phase)
    actions = {"shared.inventory": inspect}
    for key in graph(full):
        if key.startswith("ext."):
            actions[key] = lambda name=key[4:]: install(name)
    return actions


def extensions():
    actions = installers(True)
    tasks = {k: [d for d in deps if d in actions] for k, deps in graph().items() if k in actions}
    execute(tasks, actions, out/"extensions-status.json", run)


def apply(file):master('kubectl apply -f -',(out/file).read_bytes())
def workspace():
    remote(ip['GLOBAL'],'kubectl apply -f -',(out/'project.yaml').read_bytes())
    remote(ip['GLOBAL'],"kubectl get project.auth.alauda.io acp-demo-project -o name")
    apply('namespace.yaml')
    master('python3 -' + (' --devops-only' if args.devops_only else ''),(out/'volumes.py').read_bytes())

def services():
    k='kubectl -n '+ns+' '
    configs = {name:yaml.safe_load((out/(name+'.yaml')).read_text()) for name in ('gitlab','harbor','sonarqube')}
    # Process credentials only on the workload master. Never persist rendered Secret data locally.
    master('python3 -c '+shlex.quote((out/'db.py').read_text()),json.dumps(configs).encode())
    apply('nexus.yaml')
    def rollout(dep):
        master(k+'wait --for=create deploy/'+dep+' --timeout=300s && '+k+'rollout status deploy/'+dep+' --timeout=900s')
    deps = ['sonarqube-sonarqube','gitlab-webservice-default','harbor-core','harbor-jobservice','harbor-registry']
    parallel([lambda dep=dep: rollout(dep) for dep in deps] + [
        lambda: master(k+'wait --for=create sts/nexus-nxrm-ha --timeout=300s && '+k+'rollout status sts/nexus-nxrm-ha --timeout=600s')])

def tekton():
    if not master('kubectl get tektonconfig config --ignore-not-found -o name',quiet=True).strip():apply('tekton.yaml')
    master('kubectl wait --for=condition=Ready tektonconfig/config --timeout=600s')

def seed():
    master('for i in $(seq 1 100); do curl -fsS --max-time 5 http://'+ip['A']+':30090/api/system/status | grep -q UP && exit 0; sleep 5; done; exit 1')
    master('python3 -',(out/'sonar-setup.py').read_bytes())
    result=master('python3 -',(out/'devcheck.py').read_bytes(),True)
    (out/'devcheck.log').write_bytes(result)
    print(result.decode())
    for match in [b'"valid":true',b'nexus artifact match True',b'harbor project 200 health healthy']:check(match in result,'service check failed')
    git=master("kubectl -n "+ns+" exec -i deploy/gitlab-webservice-default -c webservice -- sh -c 'cd /srv/gitlab && bin/rails runner -'",(out/'gitlab-demo.rb').read_bytes(),True)
    (out/'gitlab-check.log').write_bytes(git)
    check(b'root/acp-demo' in git and re.search(rb'[0-9a-f]{40}',git),'no GitLab commit')
def secret(name,key):
    return master("kubectl -n "+ns+" get secret "+name+" -o jsonpath='{.data."+key+"}' | base64 -d",quiet=True)

def smoke():
    apply('pipeline.yaml')
    master('kubectl -n '+ns+' wait --for=condition=Succeeded pipelinerun/acp-demo-delivery-03 --timeout=420s')
def push():
    shutil.copy2(cached('crane'),out/'crane')
    with (out/'harbor-check.log').open('w') as log:
        call('bash','harbor-test.sh',input=secret('harbor-password','HARBOR_ADMIN_PASSWORD'),stdout=log,stderr=sp.STDOUT)
def local_scan():
    shutil.copy2(cached('scanner.jar'),out/'scanner.jar')
    check(os.environ.get('JAVA_HOME'),'JAVA_HOME required')
    with (out/'scan.log').open('w') as log:
        call(py,'scan.py',env=dict(os.environ,DEMO_SONAR=secret('sonarqube-root-password','password').decode()),stdout=log,stderr=sp.STDOUT)
def scan():
    import io,tarfile
    data=io.BytesIO()
    with tarfile.open(fileobj=data,mode='w') as archive:
        for path in [cached('scanner.jar'),out/'scanner.yaml',out/'sample/delivery.py']:
            archive.add(path,arcname=path.name)
    result=master('python3 -c '+shlex.quote((out/'cluster-scan.py').read_text()),data.getvalue(),True)
    (out/'scan.log').write_bytes(result)
    check(b'EXECUTION SUCCESS' in result,'see scan.log')
def health():
    result=master('python3 -',(out/'health.py').read_bytes(),True)
    (out/'devops-evidence.json').write_bytes(result)
    print(result.decode())
def verify():
    workload_tasks.verify(sys.modules[__name__])

def report(folder):
    workload_tasks.report(folder,check)

def delivery():
    sp.run(['bash',kit/'delivery/run_pipeline.sh',run],check=True)
def access():
    sp.run([py,kit/'delivery/access.py',run],check=True)
def check_packages():
    sys.path.insert(0,str(base))
    from acp_deploy_common.series_plan import preflight
    return preflight("4.4.2", delivery=True)["packages"]

def create():
    import tempfile
    with tempfile.TemporaryDirectory(dir=base, prefix=".submission-") as folder:
        spec=Path(folder)/"spec.yaml"
        spec.write_text((kit/'templates/scenario.yaml').read_text().replace('__RUN__',run))
        sp.run([py,'deployment-job/deployment_job_manager.py','start','--spec',str(spec.relative_to(base)),'--workflow-kind','scenario-workflow','--run-id',run,'--yes'],cwd=base,check=True,stdout=sp.DEVNULL)
    while True:
        state=read(job/'job-state.json')['status']
        if state=='success':return
        check(state not in ('failed','error','blocked','cancelled'),state)
        time.sleep(30)
def deploy_modules(full=True, apps_only=False):
    tasks = graph(full, apps_only)
    actions = {
        "shared.prepare": prepare, "shared.extensions": extensions, "shared.workspace": workspace,
        "container.apps" if full else "container.backend": lambda: workload_tasks.deploy(sys.modules[__name__], full),
        "container.verify": verify, "devops.services": services, "devops.tekton": tekton,
        "devops.seed": seed, "devops.push": push, "devops.smoke": smoke, "devops.health": health,
        "devops.delivery": delivery, "devops.access": access,
    }
    if not apps_only:
        actions.update(installers(full))
    execute(tasks, {key: actions[key] for key in tasks}, out/('apps-status.json' if apps_only else 'module-status.json'), run)

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('step',choices='create render prepare extensions apps seed push scan local_scan health verify delivery access deploy all report'.split())
    parser.add_argument('run',help='quick-acp-YYYYMMDD-HHMMSS-xxxx')
    parser.add_argument('--vip',help='reserved MetalLB IP')
    parser.add_argument("--devops-only",action="store_true",help="只部署 DevOps 和基础流水线依赖的 Web 后端")
    args=parser.parse_args()
    run=args.run
    check(re.fullmatch(r'quick-acp-\d{8}-\d{6}-[0-9a-f]{4}',run),'invalid run ID')
    job=base/'global-orchestrator/jobs'/run
    out=root/'work'/('replay-'+run)
    ip={}
    if args.step=='report':report(out);sys.exit()
    if args.step not in ('create','all'):
        check(yaml.safe_load((job/'spec.yaml').read_text())['acpVersion']=='4.4.2','ACP version mismatch')
        if args.step != 'render':
            check(read(job/'job-state.json')['status']=='success','deployment incomplete')
    if args.step in ('create','all','extensions','deploy'):check_packages()
    if args.step in ('all','create','deploy','delivery','prepare','push','scan','local_scan'):
        from demo_resources import ensure
        ensure(profile="delivery")
    if args.step in ('create','all'):create()
    out.mkdir(parents=True,exist_ok=True)
    with exclusive(out):
        render()
        if args.step not in ('render','create'):
            check(read(job/'job-state.json')['status']=='success','deployment incomplete')
            if args.step in ("deploy","all","apps"):
                deploy_modules(not args.devops_only, args.step == "apps")
                if args.step == "apps" and not args.devops_only:
                    handoff.container(out, master, ip["A"], ns, "已部署，演练待验证")
            else:
                globals()[args.step]()
                if args.step == "seed":
                    smoke()
