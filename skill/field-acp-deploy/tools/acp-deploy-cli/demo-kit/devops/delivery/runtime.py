import sys,os,subprocess as sp,json,hashlib,tarfile,io,shlex
from pathlib import Path
base=Path(__file__).resolve().parent
sys.path.insert(0,str(base.parents[1]))
import demo as d
run=sys.argv[1]
if not d.re.fullmatch(r'quick-acp-\d{8}-\d{6}-[a-f0-9]{4}',run):raise ValueError(run)
d.run=run
d.args=type('Args',(),{'vip':None})
d.job=d.base/'global-orchestrator/jobs'/run
d.out=d.root/'work'/('replay-'+run)
d.ip={}
d.render(write=False)
os.chdir(base)
ns=d.ns
host=d.ip['B']+':30082'
k='kubectl -n '+ns+' '
def master(cmd,data=None,quiet=False):return d.master(cmd,data,quiet)
def upload():
    sums=hashlib.sha256(Path('tools.sha256').read_bytes()).hexdigest()
    check='cd /srv/acp-demo/nfs/delivery-tools && echo "'+sums+'  tools.sha256" | sha256sum -c - >/dev/null && sha256sum -c tools.sha256 >/dev/null && echo ready || true'
    if master(check,quiet=True).strip()==b'ready':return
    buf=io.BytesIO()
    with tarfile.open(fileobj=buf,mode='w') as tar:
        for line in Path('tools.sha256').read_text().splitlines():
            digest,name=line.split()
            f=d.cache/name
            if hashlib.sha256(f.read_bytes()).hexdigest()!=digest:raise ValueError(name)
            tar.add(f,arcname=name)
        tar.add('tools.sha256')
    master('set -e; mkdir -p /srv/acp-demo/nfs/delivery-tools; cd /srv/acp-demo/nfs/delivery-tools; tar xf -; sha256sum -c tools.sha256; chmod 755 .; chmod 644 tools.sha256 *.jar *.tar',buf.getvalue())
if __name__=='__main__':
    from demo_resources import ensure
    ensure(profile="delivery")
    upload()
