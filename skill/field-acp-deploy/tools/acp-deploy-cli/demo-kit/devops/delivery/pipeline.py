from runtime import *
import yaml
PY='docker.io/library/python:3.12-alpine'
CI='localhost/acp-demo/python-ci:3.12-coverage7.6.12'
GIT='docker.io/alpine/git:v2.47.2'
JAVA=d.ip['GLOBAL']+':11443/alauda-devops-toolchain/sonarqube/sonarqube-community-build:v2026.1.0-gebbd886'
objects=[]
def add(kind,name,api='v1',**fields):
    objects.append(dict(apiVersion=api,kind=kind,metadata=dict(name=name,namespace=ns),**fields))
def role(name,group,res,verbs,**extra):
    api='rbac.authorization.k8s.io/v1'
    add('Role',name,api,rules=[dict(apiGroups=[group],resources=[res],verbs=verbs,**extra)])
    add('RoleBinding',name,api,roleRef=dict(apiGroup='rbac.authorization.k8s.io',kind='Role',name=name),subjects=[dict(kind='ServiceAccount',name=name,namespace=ns)])
def secret(name,key,item):return dict(name=name,valueFrom=dict(secretKeyRef=dict(name=key,key=item)))
def login(key):return [secret('USER_ID',key,'username'),secret('PASSWORD',key,'password')]
def env(**kw):return [dict(name=k,value=v) for k,v in kw.items()]
def code(name):return Path(name+'.py').read_text().replace('__A__',d.ip['A'])
def step(name,prog,img=PY,variables=None,mounts=None):
    if img != JAVA:
        from image_prep import CI as inputs
        if img not in inputs:
            raise ValueError("流水线镜像未纳入 GitHub 清单 "+img)
    return dict(name=name,image=img,imagePullPolicy='Never' if img in (PY,CI,GIT) else 'IfNotPresent',command=['python','-c'] if img in (PY,CI) else ['sh','-ec'],args=[prog],env=variables or [],volumeMounts=mounts or [])
for sa in ['delivery-build','delivery-rollout','delivery-trigger','delivery-runtime']:
    add('ServiceAccount',sa,automountServiceAccountToken=sa in ['delivery-rollout','delivery-trigger'])
role('delivery-rollout','apps','deployments',['get','patch'],resourceNames=['delivery-live'])
role('delivery-trigger','tekton.dev','pipelineruns',['get','list','create'])
label=dict(app='delivery-live')
add('Service','delivery-live',spec=dict(type='NodePort',selector=label,ports=[dict(port=80,targetPort=8080,nodePort=32101)]))
placeholder=dict(name='web',image=PY,imagePullPolicy='IfNotPresent',ports=[dict(containerPort=8080)],readinessProbe=dict(httpGet=dict(path='/healthz',port=8080),periodSeconds=3),resources=dict(requests=dict(cpu='25m',memory='32Mi'),limits=dict(cpu='300m',memory='128Mi')),securityContext=dict(allowPrivilegeEscalation=False,runAsUser=10001,runAsNonRoot=True,capabilities=dict(drop=['ALL'])))
add('Deployment','delivery-live','apps/v1',spec=dict(replicas=0,selector=dict(matchLabels=label),template=dict(metadata=dict(labels=label),spec=dict(serviceAccountName='delivery-runtime',automountServiceAccountToken=False,imagePullSecrets=[dict(name='delivery-pull')],containers=[placeholder]))))
tools=dict(name='tools',mountPath='/tools',readOnly=True)
work=dict(name='work',mountPath='/work')
auth=dict(name='auth',mountPath='/auth',readOnly=True)
clone="""umask 022
test "${#REV}" = 40
cd /work
cat >/tmp/ask <<'ASK'
#!/bin/sh
case "$1" in *Username*) echo "$USER_ID";; *) echo "$PASSWORD";; esac
ASK
chmod 700 /tmp/ask
export GIT_ASKPASS=/tmp/ask GIT_TERMINAL_PROMPT=0
git init -q src
cd src
git fetch -q --depth=1 http://gitlab-webservice-default:8181/root/acp-demo.git "$REV"
git checkout -q --detach FETCH_HEAD
git rev-parse HEAD > ../commit
test "$(cat ../commit)" = "$REV"
test -f release_app.py; test ! -L release_app.py
chmod 775 ..; mkdir /work/analysis; chown 1000 /work/analysis
echo "GitLab checked out $REV"
"""
unit="""cd /work/src
cat > /tmp/check.py <<'TEST'
"""+code('pipeline_checks/release')+"""
TEST
export PYTHONPATH=/work/src
python -m coverage run --source=. /tmp/check.py
python -m coverage report
python -m coverage xml -o /work/coverage.xml
"""
scan="""cd /work/src
export SONAR_USER_HOME=/tmp/sonar
java -jar /tools/scanner.jar -Dsonar.projectKey=acp-demo -Dsonar.sources=. -Dsonar.inclusions=*.py -Dsonar.python.version=3.12 -Dsonar.python.coverage.reportPaths=/work/coverage.xml -Dsonar.scanner.skipJreProvisioning=true -Dsonar.working.directory=/work/analysis -Dsonar.qualitygate.wait=true -Dsonar.scm.disabled=true -Dsonar.scm.revision="$REV"
"""
rev=env(REV='$(params.revision)')
steps=[step('checkout',clone,GIT,login('delivery-git')+rev,[work]),
       step('unit-tests',unit,CI,mounts=[work]),
       step('quality-gate',scan,JAVA,[secret('SONAR_TOKEN','delivery-sonar','token')]+env(SONAR_HOST_URL='http://sonarqube-sonarqube:9000')+rev,[work,tools]),
       step('compile',code('package_app'),mounts=[work]),
       step('nexus',code('nexus'),variables=login('delivery-nexus'),mounts=[work]),
       step('harbor',code('image'),CI,variables=env(REGISTRY=host,DOCKER_CONFIG='/auth'),mounts=[work,tools,auth])]
volumes=[dict(name='work',emptyDir={}),dict(name='tools',nfs=dict(server=d.ip['MASTER'],path='/srv/acp-demo/nfs/delivery-tools',readOnly=True)),dict(name='auth',secret=dict(secretName='delivery-push',items=[dict(key='.dockerconfigjson',path='config.json')]))]
steps[1]['command']=['sh','-ec']
def task(name,steps,params,**kw):
    return dict(name=name,params=[dict(name=n,value=v) for n,v in params.items()],taskSpec=dict(params=[dict(name=n,type='string') for n in params],steps=steps,**kw))
build=task('build',steps,dict(revision='$(params.revision)'),volumes=volumes,results=[dict(name=n,type='string') for n in ['digest','version']])
roll=task('rollout',[step('deploy',code('client')+code('deploy'),variables=rev+env(DIGEST='$(params.digest)',REGISTRY=host))],dict(revision='$(params.revision)',digest='$(tasks.build.results.digest)'))
check=task('verify',[step('http',code('verify'),variables=rev+env(VERSION='$(params.version)'))],dict(revision='$(params.revision)',version='$(tasks.build.results.version)'))
check['runAfter']=['rollout']
add('Pipeline','delivery-live','tekton.dev/v1',spec=dict(params=[dict(name='revision',type='string')],tasks=[build,roll,check]))
watch=step('git-head',code('client')+code('watch'),variables=login('delivery-git'))
add('CronJob','delivery-trigger','batch/v1',spec=dict(schedule='* * * * *',concurrencyPolicy='Forbid',successfulJobsHistoryLimit=1,failedJobsHistoryLimit=1,jobTemplate=dict(spec=dict(backoffLimit=0,activeDeadlineSeconds=50,template=dict(spec=dict(serviceAccountName='delivery-trigger',restartPolicy='Never',containers=[watch]))))))
if __name__=='__main__':
    (d.out/'delivery-live.yaml').write_text(yaml.safe_dump_all(objects,sort_keys=False))
    if '--apply' in sys.argv:
        if master(k+'get deployment delivery-live --ignore-not-found -o name',quiet=True).strip():
            objects[:]=[x for x in objects if x['kind']!='Deployment']
        master('kubectl apply -f -',yaml.safe_dump_all(objects).encode())
