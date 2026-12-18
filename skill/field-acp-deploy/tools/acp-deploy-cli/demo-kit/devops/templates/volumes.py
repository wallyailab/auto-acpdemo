import sys,json,subprocess as sp,os
ns='acp-demo-workloads'
for n,size in [('harbor-registry','8Gi'),('harbor-jobservice','1Gi'),('sonarqube-sonarqube','5Gi'),('data-acp-demo-stateful-0','256Mi')]:
 if n.startswith('data-') and '--devops-only' in sys.argv:continue
 path='/srv/acp-demo/nfs/'+n
 os.makedirs(path,exist_ok=True)
 os.chown(path,*(10000,10000) if n.startswith('harbor') else (65534,65534))
 os.chmod(path,0o770)
 def add(kind,name,spec,**meta):
  obj=dict(apiVersion='v1',kind=kind,metadata=dict(name=name,**meta),spec=spec)
  if not sp.check_output(['kubectl','-n',ns,'get',kind,name,'--ignore-not-found','-o','name']):sp.run(['kubectl','create','-f','-'],input=json.dumps(obj).encode(),check=True)
 pv='demo-'+n
 add('PersistentVolume',pv,dict(capacity=dict(storage=size),accessModes=['ReadWriteOnce'],persistentVolumeReclaimPolicy='Retain',mountOptions=['nfsvers=4.1'],nfs=dict(server='__MASTER__',path=path),claimRef=dict(namespace=ns,name=n)))
 if n.startswith('sonar'):continue
 if not sp.check_output(['kubectl','-n',ns,'get','pvc',n,'--ignore-not-found','-o','name']):
  add('PersistentVolumeClaim',n,dict(accessModes=['ReadWriteOnce'],volumeName=pv,storageClassName='',resources=dict(requests=dict(storage=size))),namespace=ns,labels={'acp.autodemo/demo-id':'stateful-storage','app.kubernetes.io/managed-by':'acp-autodemo'} if n.startswith('data') else {})
