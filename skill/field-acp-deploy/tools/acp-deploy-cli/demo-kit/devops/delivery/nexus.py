import base64,os,urllib.request as u,urllib.error as e,hashlib
from pathlib import Path
os.chdir('/work')
rev=Path('commit').read_text().strip()
version=Path('version').read_text()+'-'+rev[:12]
url='http://nexus-nxrm-ha/repository/maven-releases/io/alauda/release/'+version+'/release-'+version+'.zip'
auth='Basic '+base64.b64encode((os.environ['USER_ID']+':'+os.environ['PASSWORD']).encode()).decode()
headers={'Authorization':auth,'Content-Type':'application/octet-stream'}
def read():return u.urlopen(u.Request(url,headers=headers),timeout=20).read()
try:data=read()
except e.HTTPError as err:
    if err.code!=404:raise
    u.urlopen(u.Request(url,Path('app.zip').read_bytes(),headers=headers,method='PUT'),timeout=20).close()
    data=read()
if hashlib.sha256(data).hexdigest()!=Path('sha256').read_text():raise ValueError('artifact mismatch')
Path('verified.zip').write_bytes(data)
print('Nexus round trip OK',url)
