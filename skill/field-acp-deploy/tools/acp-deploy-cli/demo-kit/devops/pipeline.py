"""Generate a Tekton v1 delivery pipeline. All credentials are CSI volumes."""
import json
NS = 'acp-java'
NAME = 'java-board'
CONFIG = dict(git='gitconfig', maven='settings', sonarqube='sonar-scanner',
              harbor='registry-config', k8s='kubeconfig')

def manifests(registry, git, harbor, node, revision):
    hub = registry + '/alauda-pipelines-catalog/hub/'
    maven = hub+'maven:v3.9-jdk21'
    steps = []
    def step(name, image, script, **extra):
        steps.append(dict(name=name,image=image,workingDir='/workspace/source',
                          script='#!/bin/sh\nset -eu\n'+script,**extra))
    step('checkout', hub+'git-init:v1.1', '''
export GIT_CONFIG_GLOBAL=/workspace/git/.gitconfig
git clone --depth 20 "$REPO" repo
cp -R repo/. .
rm -rf repo
if [ "$REV" != main ]; then
  echo "$REV" | grep -Eq '^[a-f0-9]{40}$'
  git -c safe.directory=/workspace/source checkout --detach "$REV"
fi
git -c safe.directory=/workspace/source rev-parse HEAD > .revision
printf %s "$(cat .revision)" > "$(results.revision.path)"
''',env=[dict(name='REPO',value=git+'/root/java-board.git'),dict(name='REV',value='$(params.revision)')])
    step('test-package',maven,'''
mvn -B -ntp -Dmaven.repo.local=/workspace/maven-cache/repository -s /workspace/maven/settings.xml clean verify
test -s target/app.jar
''')
    step('quality-gate',hub+'sonarqube-scanner:v8.0','''
sonar-scanner -Dproject.settings=/workspace/sonarqube/sonar-project.properties \\
 -Dsonar.projectKey=java-board -Dsonar.sources=src/main/java \\
 -Dsonar.java.binaries=target/classes -Dsonar.qualitygate.wait=true \\
 -Dsonar.scm.revision="$(cat .revision)"
''')
    step('build-publish',hub+'buildah:v1.33',f'''
image=connectors-harbor-plugin-proxy.connectors-operator.svc.cluster.local/namespaces/acp-java/connectors/java-harbor/java-board/app:$(cat .revision)
base={hub}maven@sha256:e2e526cd54c935bd1ced259407009adc3b3d4325976965b0166dbd9d1dadeb2f
buildah --storage-driver=vfs pull --tls-verify=false "$base"
buildah --storage-driver=vfs bud --pull=never --isolation=chroot --build-arg BASE="$base" --build-arg COMMIT="$(cat .revision)" -t "$image" .
buildah --storage-driver=vfs push --authfile /workspace/harbor/config.json --tls-verify=false --digestfile digest "$image" "docker://$image"
printf %s "$(cat digest)" > "$(results.digest.path)"
''')
    step('rollout',hub+'kubectl:v1.33',f'''
export KUBECONFIG=/workspace/k8s/kubeconfig
kubectl -n acp-java set image deploy/java-board app={harbor}/java-board/app@$(cat digest)
kubectl -n acp-java scale deploy/java-board --replicas=1
kubectl -n acp-java rollout status deploy/java-board --timeout=180s
''')
    for item,connector in zip(steps,CONFIG):
        item['workspaces']=[dict(name='source'),dict(name=connector)]
    steps[1]['workspaces'].append(dict(name='maven-cache'))
    param=dict(name='revision',type='string')
    ws=[dict(name=k) for k in ['source',*CONFIG,'maven-cache']]
    task=dict(name='delivery',params=[dict(name='revision',value='$(params.revision)')],
              workspaces=[dict(name=w['name'],workspace=w['name']) for w in ws],
              taskSpec=dict(params=[param],workspaces=ws,steps=steps))
    pipeline=dict(apiVersion='tekton.dev/v1',kind='Pipeline',metadata=dict(name=NAME,namespace=NS),
                  spec=dict(params=[param],workspaces=ws,tasks=[task]))
    task["taskSpec"]["results"]=[dict(name=k,type="string") for k in ("revision","digest")]
    pipeline["spec"]["results"]=[dict(name=k,type="string",value="$(tasks.delivery.results."+k+")")
                                 for k in ("revision","digest")]
    volumes=[dict(name='source',emptyDir={})]
    for k,c in CONFIG.items():
        attrs={'connector.name':'java-'+k,'connector.namespace':NS,'configuration.names':c}
        volumes.append(dict(name=k,csi=dict(driver='connectors-csi',readOnly=True,volumeAttributes=attrs)))
    volumes.append(dict(name='maven-cache',persistentVolumeClaim=dict(claimName='maven-cache')))
    run=dict(apiVersion='tekton.dev/v1',kind='PipelineRun',metadata=dict(generateName=NAME+'-',namespace=NS),
             spec=dict(pipelineRef=dict(name=NAME),params=[dict(name='revision',value=revision)],
                       taskRunTemplate=dict(serviceAccountName='java-ci',podTemplate=dict(nodeSelector={'kubernetes.io/hostname':node})),
                       workspaces=volumes))
    return pipeline,run
