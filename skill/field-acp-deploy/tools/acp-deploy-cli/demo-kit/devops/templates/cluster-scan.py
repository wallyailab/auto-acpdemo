"""Run on workload master. Only the temporary analysis pod gets a scoped token."""
import base64,json,subprocess as sp,sys,uuid,urllib.request as u,urllib.parse as p,tarfile
from pathlib import Path
k=['kubectl','-n','acp-demo-workloads']
url='http://__A__:30090'
name='demo-'+uuid.uuid4().hex[:10]
pwd=json.loads(sp.check_output(k+['get','secret','sonarqube-root-password','-o','json']))['data']['password']
auth='Basic '+base64.b64encode(b'admin:'+base64.b64decode(pwd)).decode()
def post(path,**params):
    r=u.Request(url+'/api/user_tokens/'+path,p.urlencode(params).encode(),headers={'Authorization':auth})
    return u.urlopen(r,timeout=15).read()
with tarfile.open(fileobj=sys.stdin.buffer,mode='r|') as src:
    files={m.name:src.extractfile(m).read() for m in src if m.name in ['scanner.yaml','scanner.jar','delivery.py']}
pod=sp.check_output(k+['create','-f','-','-o','name'],input=files['scanner.yaml']).decode().strip()
try:
    sp.run(k+['wait','--for=condition=Ready',pod,'--timeout=220s'],check=True)
    remote=k+['exec','-i',pod,'--','sh','-ec']
    for file in ['scanner.jar','delivery.py']:
        sp.run(remote+['mkdir -p /tmp/src; cat >/tmp/'+('src/' if file.endswith('py') else '')+file],input=files[file],check=True)
    token=json.loads(post('generate',name=name,type='PROJECT_ANALYSIS_TOKEN',projectKey='acp-demo'))['token']
    try:
        sp.run(remote+['''read -r SONAR_TOKEN
export SONAR_TOKEN SONAR_HOST_URL=http://sonarqube-sonarqube:9000 SONAR_USER_HOME=/tmp/sonar
cd /tmp/src
java -jar /tmp/scanner.jar -Dsonar.projectKey=acp-demo -Dsonar.sources=. -Dsonar.python.version=3.11 -Dsonar.scanner.skipJreProvisioning=true -Dsonar.qualitygate.wait=true
'''],input=(token+'\n').encode(),check=True)
    finally:post('revoke',name=name)
finally:sp.run(k+['delete',pod,'--wait=false'])
