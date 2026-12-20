"""Render a versioned Tekton catalog for the current installation."""
from copy import deepcopy
import yaml

def catalog(pipeline,run,version='1.0'):
    files={'README.md':'# Java 发布目录\n先安装 java-delivery，再安装 java-board。\n','OWNERS':'approvers:\n  - root\n'}
    pipeline=deepcopy(pipeline)
    entry=pipeline['spec']['tasks'][0]
    task=dict(apiVersion='tekton.dev/v1',kind='Task',metadata=dict(name='java-delivery'),spec=entry.pop('taskSpec'))
    entry['taskRef']=hub_ref('task','java-delivery',version)
    sample=deepcopy(run)
    sample['kind']='TaskRun'
    sample['spec'].pop('pipelineRef')
    sample['spec']['taskRef']=entry['taskRef']
    sample['spec'].update(sample['spec'].pop('taskRunTemplate'))
    for item,example in [(task,sample),(pipeline,run)]:
        item['spec']['description']='Build, analyze and deploy the Java release board on ACP.'
        meta=item['metadata']
        meta.pop('namespace',None)
        meta['labels']={'app.kubernetes.io/version':version}
        meta['annotations']={'tekton.dev/pipelines.minVersion':'1.0.0','tekton.dev/displayName':meta['name'],'tekton.dev/tags':'java,maven,acp'}
        name=meta['name']
        prefix=f"{item['kind'].lower()}/{name}/{version}/"
        files[prefix+name+'.yaml']=yaml.safe_dump(item,sort_keys=False)
        files[prefix+'samples/run.yaml']=yaml.safe_dump(example,sort_keys=False)
        files[prefix+'OWNERS']=files['OWNERS']
        files[prefix+'README.md']=f'# {name}\n在 acp-java 使用五个连接器和 maven-cache PVC 发布 Java 应用。\n'
    return files

def hub_ref(kind,name,version):
    values=dict(type='artifact',catalog='java-'+kind+'s',kind=kind,name=name,version=version)
    return dict(resolver='hub',params=[dict(name=k,value=v) for k,v in values.items()])
