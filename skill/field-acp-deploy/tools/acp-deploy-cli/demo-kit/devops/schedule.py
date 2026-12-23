import json
from connect import NS,resource,apply

def schedule(run,registry):
    import copy
    run=copy.deepcopy(run)
    run['metadata'].setdefault('labels',{})['demo.acp/source']='schedule'
    name='java-schedule'
    api='rbac.authorization.k8s.io/v1'
    apply(resource('ServiceAccount',name))
    apply(resource('Role',name,api,rules=[dict(apiGroups=['tekton.dev'],resources=['pipelineruns'],verbs=['create'])]))
    apply(resource('RoleBinding',name,api,roleRef=dict(apiGroup='rbac.authorization.k8s.io',kind='Role',name=name),subjects=[dict(kind='ServiceAccount',name=name,namespace=NS)]))
    cmd="kubectl create -f - <<'RUN'\n"+json.dumps(run)+"\nRUN"
    pod=dict(serviceAccountName=name,restartPolicy='Never',containers=[dict(name='create-run',image=registry+'/alauda-pipelines-catalog/hub/kubectl:v1.33',command=['/bin/sh','-ec',cmd])])
    apply(resource('CronJob',name,'batch/v1',spec=dict(schedule='0 9 * * 1-5',timeZone='Asia/Shanghai',suspend=True,concurrencyPolicy='Forbid',jobTemplate=dict(spec=dict(backoffLimit=0,template=dict(spec=pod))))))
