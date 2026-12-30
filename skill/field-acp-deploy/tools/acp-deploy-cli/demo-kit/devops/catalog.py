"""Render a versioned Tekton catalog for the current installation."""
from copy import deepcopy
import yaml

def catalog(pipeline,run,tasks,version='1.0'):
    files={'README.md':'# Java 发布目录\n先安装五个 java-* Task，再安装 java-board。\n','OWNERS':'approvers:\n  - root\n'}
    pipeline=deepcopy(pipeline)
    by_name={t['metadata']['name']:deepcopy(t) for t in tasks}
    values={'$(params.'+p['name']+')':p['default'] for p in pipeline['spec']['params']}
    values['$(tasks.git-clone.results.revision)']='0'*40
    values['$(tasks.buildah.results.image)']=values['$(params.image)']+'@sha256:'+'0'*64
    items=[]
    for entry in pipeline['spec']['tasks']:
        name=entry['taskRef']['name']
        entry['taskRef']=hub_ref('task',name,version)
        sample=deepcopy(run)
        sample['kind']='TaskRun'
        sample['metadata']['generateName']=name+'-'
        spec=sample['spec']
        spec.pop('pipelineRef')
        spec['taskRef']=entry['taskRef']
        spec.update(spec.pop('taskRunTemplate'))
        spec['params']=[dict(name=p['name'],value=values.get(p['value'],p['value'])) for p in entry['params']]
        names={w['name'] for w in entry['workspaces']}
        spec['workspaces']=[w for w in spec['workspaces'] if w['name'] in names]
        items.append((by_name[name],sample))
    for item,example in items+[(pipeline,run)]:
        item['spec'].setdefault('description','Build, analyze and deploy the Java release board on ACP.')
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
