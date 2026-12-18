import json,ssl,urllib.request as u,urllib.error as e,os,time,re,base64
from pathlib import Path
sa=Path('/var/run/secrets/kubernetes.io/serviceaccount')
ctx=ssl.create_default_context(cafile=str(sa/'ca.crt'))
ns=sa.joinpath('namespace').read_text().strip()
def api(path,body=None,method=None):
    headers={'Authorization':'Bearer '+sa.joinpath('token').read_text().strip(),'Content-Type':'application/strategic-merge-patch+json' if method=='PATCH' else 'application/json'}
    r=u.Request('https://kubernetes.default.svc/apis/'+path.replace('{ns}',ns),json.dumps(body).encode() if body else None,headers=headers,method=method)
    return json.load(u.urlopen(r,context=ctx,timeout=15))
