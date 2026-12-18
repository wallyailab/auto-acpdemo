import subprocess as sp,os,requests,uuid,base64,json
url='http://__A__:30090'
name='demo-'+uuid.uuid4().hex[:10]
def post(path,**params):
 r=requests.post(url+'/api/user_tokens/'+path,data=params,auth=('admin',os.environ['DEMO_SONAR']),timeout=12)
 r.raise_for_status()
 return r
token=post('generate',name=name,type='PROJECT_ANALYSIS_TOKEN',projectKey='acp-demo').json()['token']
try:
 env={**os.environ,'SONAR_TOKEN':token,'SONAR_HOST_URL':url,'SONAR_USER_HOME':os.path.abspath('.scanner-cache')}
 del env['DEMO_SONAR']
 sp.run([env['JAVA_HOME']+'/bin/java','-jar','../scanner.jar','-Dsonar.projectKey=acp-demo','-Dsonar.sources=.','-Dsonar.python.version=3.11','-Dsonar.scanner.skipJreProvisioning=true','-Dsonar.qualitygate.wait=true'],cwd='sample',env=env,check=True)
finally:post('revoke',name=name)
