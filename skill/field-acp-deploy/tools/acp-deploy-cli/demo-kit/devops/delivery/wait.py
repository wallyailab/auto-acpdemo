from runtime import *
import time,re
version=sys.argv[2]
sha=(d.out/('release-'+version+'.txt')).read_text().strip()
if not re.fullmatch('[0-9a-f]{40}',sha):raise ValueError('invalid revision')
name='delivery-'+sha[:16]
if len(sys.argv)>3:name=sys.argv[3]
if not re.fullmatch('delivery-[0-9a-z-]+',name):raise ValueError('invalid run')
cmd=k+"wait --for=create pipelinerun/"+name+" --timeout=180s && "+k+"wait --for=jsonpath='{.status.completionTime}' pipelinerun/"+name+" --timeout=900s"
master(cmd)
sp.run([sys.executable,'evidence.py',run,name],check=True)
