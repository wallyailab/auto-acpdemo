"""Version-locked DevOps extensions. Concurrent staging, two Violet writers per job."""
import re
from urllib.parse import urlsplit
import base64
import fcntl
import json
from pathlib import Path
import shlex
import threading

import package_guard as guard
from transfer import slot

HERE=Path(__file__).parent
PLUGINS={'application-services-core','artifacthub-shim'}

# The upload helper reads credentials on stdin and suppresses Violet's command line.
PUSH="""import json,sys,subprocess
ip,dest,file,user,pw,reg,rpw,operator=json.load(sys.stdin)
args=['./violet','push',file,'--platform-address','https://'+ip,'--platform-username',user,'--platform-password',pw,
      '--dest-repo',dest,'--username',reg,'--password',rpw]
if operator:args+=['--target-catalog-source','platform']
p=subprocess.run(args,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
sys.exit(p.returncode)
"""


class Extensions:
    def __init__(self, cluster):
        self.cluster=cluster
        self.inv=guard.Inventory(cluster.version)
        self.slots=threading.BoundedSemaphore(2)
        self.folder=cluster.folder/'dependencies'
        self.folder.mkdir(exist_ok=True,parents=True)

    def inventory(self):
        self.snapshot=guard.read_inventory(lambda: json.loads(self.cluster.ssh(guard.inventory_command())))

    def stage(self,name,version,archive):
        c=self.cluster
        host=c.workers[-1]
        # Do not import large toolchain bundles into a registry on the system disk.
        if c.version.startswith('4.5.'):
            c.ssh('mountpoint -q /cpaas/registry && test "$(findmnt -n -M /cpaas/registry -o SOURCE)" = /dev/vdb && test "$(df -Pm /cpaas/registry | tail -1 | awk \'{print $4}\')" -gt 4096',host=c.registry)
        entry=guard.resolve([name],self.folder/('java-'+name+'.json'),self.inv)[name]
        if entry['archive']!=archive:
            raise ValueError('清单冲突 '+name)
        url=shlex.quote(entry['url'])
        violet=shlex.quote(guard.BASE.rstrip('/')+'/'+urlsplit(entry['url']).path.strip('/').split('/')[0]+'/violet/latest/violet_linux_amd64?download=1')
        with self.slots:
            path=c.ssh('umask 077; mktemp -d /var/tmp/acp-java.XXXXXXXX',host=host)
            if not re.fullmatch(r'/var/tmp/acp-java\.[a-zA-Z0-9]{8}',path):
                raise RuntimeError('临时目录无效')
            try:
                info=c.ssh(f"""set -eu
cd {path}
tool=/var/tmp/acp-violet-{c.run}
( flock -x 9; if ! test -x "$tool"; then curl -fsSL --retry 2 {violet} -o "$tool.part"; chmod 700 "$tool.part"; mv "$tool.part" "$tool"; fi ) 9>"$tool.lock"
ln -s "$tool" violet
curl -fsSL --retry 2 {url} -o {archive}
{("./violet show --all " + archive) if c.version.startswith('4.5.') else ""}""",host=host)
                if c.version.startswith('4.5.') and ('linux/amd64' not in info or ('Version: '+version.lstrip('v')) not in info.replace('Version: v','Version: ')):
                    raise ValueError('Violet 版本或架构不符 '+name)
                with slot(self.folder,name,limit=2):
                    if c.version.startswith('4.5.'):
                        auth=c.auth
                    else:
                        reg=json.loads(c.ssh('kubectl -n cpaas-system get secret registry-admin -o json'))['data']
                        auth=[base64.b64decode(reg[k]).decode() for k in ('username','password')]
                    user=c.values['global']['admin']
                    payload=[c.master,c.registry,archive,user['username'],user['password'],
                             *auth,name not in PLUGINS]
                    c.ssh('cd '+path+' && python3 -c '+shlex.quote(PUSH),json.dumps(payload),host)
            finally:
                c.ssh('rm -f -- '+path+'/violet '+path+'/'+archive+'; rmdir '+path,host=host)

    def install(self,name, *, reconcile=False):
        product,modules,csvs=self.snapshot
        version=guard.expected_version(name,self.inv)
        action=guard.package_actions([name],product,modules['items'],csvs['items'],
                                     inventory=self.inv,specs={name:dict(plugin=name in PLUGINS,pinnedDevOps=True)})[name]
        if reconcile and action!='installed':
            raise RuntimeError('扩展未通过恢复核验 '+name)
        if action=='upload':
            self.stage(name,version,guard.pinned(name,self.inv))
        c=self.cluster
        if name in PLUGINS:
            c.provision('plugin',name,version)
        else:
            if action!='installed':
                channel=guard.pinned(name,self.inv).split('.')[1]
                c.ssh('python3 - '+shlex.join([name,channel,version]),(HERE/'subscribe.py').read_text())
            if name in ('connectors-operator','tektoncd-operator'):
                c.provision('configure',name)
