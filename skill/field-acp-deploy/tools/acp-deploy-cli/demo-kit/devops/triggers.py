from connect import *
import copy
def configure(run,project):
    rb='rbac.authorization.k8s.io/v1'
    name='java-push'
    apply(resource('ServiceAccount',name))
    for suffix,kind in [('roles','RoleBinding'),('clusterroles','ClusterRoleBinding')]:
        ref=dict(kind='ClusterRole',apiGroup='rbac.authorization.k8s.io',name='tekton-triggers-eventlistener-'+suffix)
        obj=resource(kind,'acp-java-push',rb,roleRef=ref,subjects=[dict(name=name,namespace=NS,kind='ServiceAccount')])
        if kind=='ClusterRoleBinding':del obj['metadata']['namespace']
        apply(obj)
    if not kub('get','secret',name,'--ignore-not-found','-o','name'):
        secret(name,'Opaque',token=secrets.token_hex(32))
    def trigger(kind,**spec):
        apply(resource(kind,name,'triggers.tekton.dev/v1beta1',spec=spec))
    trigger('TriggerBinding',params=[dict(name='revision',value='$(body.checkout_sha)')])
    template=copy.deepcopy(run)
    template['metadata'].setdefault('labels',{})['demo.acp/source']='webhook'
    template['spec']['params'][0]['value']='$(tt.params.revision)'
    trigger('TriggerTemplate',params=[dict(name='revision')],resourcetemplates=[template])
    git=dict(ref=dict(name='gitlab'),params=[dict(name='secretRef',value=dict(secretName=name,secretKey='token')),dict(name='eventTypes',value=['Push Hook'])])
    expr=f"body.project.id == {int(project)} && body.ref == 'refs/heads/main' && body.checkout_sha.matches('^[0-9a-f]{{40}}$')"
    cel=dict(ref=dict(name='cel'),params=[dict(name='filter',value=expr)])
    trigger('EventListener',serviceAccountName=name,triggers=[dict(name=name,interceptors=[git,cel],bindings=[dict(ref=name)],template=dict(ref=name))])
if __name__=='__main__':configure(json.load(sys.stdin),int(sys.argv[1]))
