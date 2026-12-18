from urllib.parse import urlsplit
url='http://gitlab-webservice-default:8181/root/acp-demo.git/info/refs?service=git-upload-pack'
cred=base64.b64encode((os.environ['USER_ID']+':'+os.environ['PASSWORD']).encode()).decode()
refs=u.urlopen(u.Request(url,headers={'Authorization':'Basic '+cred}),timeout=15).read()
match=re.search(rb'([0-9a-f]{40}) HEAD\x00',refs)
if not match:raise ValueError('GitLab HEAD missing')
rev=match.group(1).decode()
path='tekton.dev/v1/namespaces/{ns}/pipelineruns'
name='delivery-'+rev[:16]
try:
    api(path+'/'+name)
    print('Already scheduled',rev)
except e.HTTPError as err:
    if err.code!=404:raise
    active=api(path+'?labelSelector=delivery%3Dlive')['items']
    if any(not i.get('status',{}).get('completionTime') for i in active):print('A release is running')
    else:
        api(path,dict(apiVersion='tekton.dev/v1',kind='PipelineRun',metadata=dict(name=name,namespace=ns,labels=dict(delivery='live')),spec=dict(pipelineRef=dict(name='delivery-live'),params=[dict(name='revision',value=rev)],taskRunTemplate=dict(serviceAccountName='delivery-build'),taskRunSpecs=[dict(pipelineTaskName='rollout',serviceAccountName='delivery-rollout')])))
        print('Triggered',name,rev)
