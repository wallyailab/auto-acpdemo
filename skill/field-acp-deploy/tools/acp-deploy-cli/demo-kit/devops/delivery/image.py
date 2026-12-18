import io,os,tarfile,json,hashlib,gzip,subprocess as sp
from pathlib import Path
os.chdir('/work')
registry=os.environ['REGISTRY']
rev=Path('commit').read_text().strip()
version=Path('version').read_text()
tag=registry+'/acp-demo/release:'+version+'-'+rev[:12]
layout=Path('layout')
layout.mkdir()
with tarfile.open('/tools/python.tar') as archive:archive.extractall(layout,filter='data')
def sha(b):return hashlib.sha256(b).hexdigest()
def path(d):return layout/'blobs'/d.replace(':','/')
def load(desc):return json.loads(path(desc['digest']).read_bytes())
def put(data,kind):
    b=data if isinstance(data,bytes) else json.dumps(data,separators=(',',':')).encode()
    digest='sha256:'+sha(b)
    path(digest).write_bytes(b)
    return dict(mediaType='application/vnd.oci.image.'+kind,digest=digest,size=len(b))
index=json.loads((layout/'index.json').read_text())
manifest=load(index['manifests'][0])
cfg=load(manifest['config'])
buf=io.BytesIO()
with tarfile.open(fileobj=buf,mode='w') as tar:
    payload=Path('verified.zip').read_bytes()
    site=tarfile.TarInfo('srv/site/')
    site.type=tarfile.DIRTYPE
    site.uid=site.gid=10001
    site.mode=0o750
    tar.addfile(site)
    entry=tarfile.TarInfo('opt/release.zip')
    entry.size=len(payload)
    tar.addfile(entry,io.BytesIO(payload))
raw=buf.getvalue()
cfg['rootfs']['diff_ids'].append('sha256:'+sha(raw))
cfg['history'].append(dict(created_by='ACP build '+rev))
cfg['config'].update(User='10001',Entrypoint=['/bin/sh','-ec','python /opt/release.zip && exec python -m http.server 8080 --directory /srv/site'],Cmd=[],Labels={'org.opencontainers.image.revision':rev,'org.opencontainers.image.version':version})
cfg['config']['Env'].append('RELEASE_COMMIT='+rev)
manifest['layers'].append(put(gzip.compress(raw,mtime=0),'layer.v1.tar+gzip'))
manifest['config']=put(cfg,'config.v1+json')
desc=put(manifest,'manifest.v1+json')
index['manifests']=[desc]
(layout/'index.json').write_text(json.dumps(index))
sp.run(['/usr/local/bin/crane','push','--insecure',str(layout),tag],check=True)
actual=sp.check_output(['/usr/local/bin/crane','digest','--insecure',tag]).decode().strip()
if actual!=desc['digest']:raise ValueError('registry digest mismatch')
Path('/tekton/results/digest').write_text(actual)
Path('/tekton/results/version').write_text(version)
print('Harbor verified',tag,actual)
