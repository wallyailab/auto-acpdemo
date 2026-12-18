import json,subprocess as sp,sys
items=json.load(sys.stdin)['items']
for obj in items:
    meta=obj['metadata']
    if obj['kind']=='ArtifactVersion':
        name=meta['labels']['cpaas.io/artifact-version']
        uid=sp.check_output(['kubectl','-n','cpaas-system','get','artifact.app.alauda.io',name,'-o','jsonpath={.metadata.uid}']).decode()
        meta['ownerReferences']=[dict(apiVersion=obj['apiVersion'],name=name,uid=uid,kind='Artifact',controller=True,blockOwnerDeletion=True)]
    sp.run(['kubectl','apply','-f','-'],input=json.dumps(obj).encode(),check=True)
