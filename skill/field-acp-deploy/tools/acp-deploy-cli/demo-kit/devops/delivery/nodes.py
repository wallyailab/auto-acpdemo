from runtime import *
from image_prep import prepare, CI
from concurrent.futures import ThreadPoolExecutor
def node(name):
    script="""set -eu
dir2=/etc/containerd/certs.d/__HOST__
mkdir -p "$dir2"
if ! test -e "$dir2/hosts.toml";then
  printf 'server = "http://__HOST__"\n' > "$dir2/hosts.toml"
fi
grep -q 'http://__HOST__' "$dir2/hosts.toml"
""".replace('__MASTER__',d.ip['MASTER']).replace('__HOST__',host)
    d.remote(d.ip[name],'bash -s',script.encode())
def configure():
    prepare([d.ip[n] for n in 'ABC'], CI)
    with ThreadPoolExecutor(3) as pool:list(pool.map(node,'ABC'))

if __name__=='__main__':
    from demo_resources import ensure
    ensure(profile="delivery")
    configure()
