from runtime import *
import re
revision=sys.argv[2]
if not re.fullmatch('[a-f0-9]{40}',revision):raise ValueError('commit required')
obj=dict(apiVersion='tekton.dev/v1',kind='PipelineRun',metadata=dict(generateName='delivery-'+revision[:8]+'-',namespace=ns,labels=dict(delivery='live')),spec=dict(pipelineRef=dict(name='delivery-live'),params=[dict(name='revision',value=revision)],taskRunTemplate=dict(serviceAccountName='delivery-build'),taskRunSpecs=[dict(pipelineTaskName='rollout',serviceAccountName='delivery-rollout')]))
master('kubectl create -f -',json.dumps(obj).encode())
