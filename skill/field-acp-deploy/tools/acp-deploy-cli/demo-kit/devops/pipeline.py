"""Five namespace Tasks with explicit Tekton parameters and isolated credentials."""
NS = 'acp-java'
NAME = 'java-board'
CONFIG = dict(git='gitconfig', maven='settings', sonarqube='sonar-scanner',
              harbor='registry-config', k8s='kubeconfig')
LABEL = 'demo.acp/pipeline'


def resources(registry, git, harbor, node, revision, external=False):
    hub = registry + '/alauda-pipelines-catalog/hub/'
    repo = git + '/root/java-board.git'
    image = harbor + '/java-board/app'
    proxy = 'connectors-harbor-plugin-proxy.connectors-operator.svc.cluster.local/namespaces/acp-java/connectors/java-harbor/'
    defaults = {
        'git-revision': ('main', 'Git 分支或完整提交号'),
        'git-url': (repo, 'GitLab 仓库地址'),
        'image': (image, 'Harbor 镜像仓库路径，默认以提交号作为标签'),
        'sonar-project-key': (NAME, 'SonarQube 项目 Key'),
        'namespace': (NS, '目标命名空间'),
        'deployment': (NAME, '要更新的 Deployment'),
        'container': ('app', '目标容器'),
    }
    params = [dict(name=k, type='string', description=d, default=v)
              for k, (v, d) in defaults.items()]
    ws = [dict(name=k) for k in ['source', *CONFIG, 'maven-cache']]
    tasks, graph = [], []

    def add(name, title, step, tool, connector, fields, script, results=()):
        workspaces = ['source', connector] + (['maven-cache'] if connector == 'maven' else [])
        bindings, declarations, env = [], [], []
        for key, (value, desc) in fields.items():
            bindings.append(dict(name=key, value=value))
            declarations.append(dict(name=key, type='string', description=desc))
            env.append(dict(name=key.upper().replace('-', '_'), value='$(params.'+key+')'))
        container = dict(name=step, image=hub+tool, workingDir='/workspace/source',
                         env=env, script='#!/bin/sh\nset -eu\n'+script.strip()+'\n')
        spec = dict(description=title, params=declarations,
                    workspaces=[dict(name=k) for k in workspaces], steps=[container])
        if results:
            spec['results'] = [dict(name=k, type='string') for k in results]
        ref = 'java-' + name
        tasks.append(dict(apiVersion='tekton.dev/v1', kind='Task',
                          metadata=dict(name=ref, namespace=NS, labels={LABEL: NAME}), spec=spec))
        entry = dict(name=name, taskRef=dict(name=ref, kind='Task'), params=bindings,
                     workspaces=[dict(name=k, workspace=k) for k in workspaces])
        if graph:
            entry['runAfter'] = [graph[-1]['name']]
        graph.append(entry)

    def param(k):
        return '$(params.'+k+')', defaults[k][1]

    add('git-clone', '从 GitLab 检出 Java 项目', 'checkout', 'git-init:v1.1', 'git',
        {'url': param('git-url'), 'revision': param('git-revision')}, '''
export GIT_CONFIG_GLOBAL=/workspace/git/.gitconfig
git clone --depth 20 -- "$URL" repo
cd repo
if echo "$REVISION" | grep -Eq '^[a-f0-9]{40}$'; then
  git fetch --depth 1 origin "$REVISION"
  git checkout --detach "$REVISION"
else
  git check-ref-format --branch "$REVISION" >/dev/null
  git fetch --depth 1 origin "refs/heads/$REVISION"
  git checkout --detach FETCH_HEAD
fi
printf %s "$(git rev-parse HEAD)" > "$(results.revision.path)"
''', ['revision'])
    add('maven', '编译、单元测试和打包', 'test-package', 'maven:v3.9-jdk21', 'maven',
        {'goals': ('clean verify', 'Maven 生命周期目标，空格分隔'),
         'pom': ('pom.xml', '项目 POM 路径')}, '''
cd repo
set -f
mvn -B -ntp -Dmaven.repo.local=/workspace/maven-cache/repository -s /workspace/maven/settings.xml -f "$POM" $GOALS
test -s target/app.jar
''')
    commit = ('$(tasks.git-clone.results.revision)', '实际检出的 Git 提交号')
    add('sonarqube', '扫描 Java 源码并等待质量门禁', 'quality-gate', 'sonarqube-scanner:v8.0', 'sonarqube',
        {'sonar-project-key': param('sonar-project-key'), 'revision': commit,
         'sources': ('src/main/java', '源码目录'), 'java-binaries': ('target/classes', '字节码目录'),
         'quality-gate-wait': ('true', '等待质量门禁结果')}, '''
cd repo
sonar-scanner -Dproject.settings=/workspace/sonarqube/sonar-project.properties -Dsonar.projectKey="$SONAR_PROJECT_KEY" -Dsonar.sources="$SOURCES" -Dsonar.java.binaries="$JAVA_BINARIES" -Dsonar.qualitygate.wait="$QUALITY_GATE_WAIT" -Dsonar.scm.revision="$REVISION"
''')
    auth = '--authfile /var/run/base-auth/.dockerconfigjson ' if external else ''
    add('buildah', '构建镜像并推送到 Harbor', 'build-publish', 'buildah:v1.33', 'harbor',
        {'image': param('image'), 'revision': commit, 'context': ('.', '构建上下文'),
         'dockerfile': ('Dockerfile', '构建文件'), 'tls-verify': ('false', '演示仓库 TLS 校验')}, f'''
cd repo
case "$IMAGE" in {harbor}/*) ;; *) echo "Harbor 地址不匹配"; exit 1;; esac
path=${{IMAGE#*/}}
case "$path" in *:*) tagged="$path";; *) tagged="$path:$REVISION";; esac
dest="{proxy}$tagged"
base={hub}maven@sha256:e2e526cd54c935bd1ced259407009adc3b3d4325976965b0166dbd9d1dadeb2f
buildah --storage-driver=vfs pull {auth}--tls-verify=false "$base"
buildah --storage-driver=vfs bud --pull=never --isolation=chroot --build-arg BASE="$base" --build-arg COMMIT="$REVISION" -f "$DOCKERFILE" -t "$dest" "$CONTEXT"
buildah --storage-driver=vfs push --authfile /workspace/harbor/config.json --tls-verify="$TLS_VERIFY" --digestfile digest "$dest" "docker://$dest"
printf %s "$(cat digest)" > "$(results.digest.path)"
printf %s "{harbor}/${{tagged%:*}}@$(cat digest)" > "$(results.image.path)"
''', ['digest', 'image'])
    if external:
        spec = tasks[-1]['spec']
        spec['volumes'] = [dict(name='base-auth', secret=dict(secretName='global-registry-auth'))]
        spec['steps'][0]['volumeMounts'] = [dict(name='base-auth', mountPath='/var/run/base-auth', readOnly=True)]
    add('kubectl', '按镜像摘要更新 Deployment 并等待就绪', 'rollout', 'kubectl:v1.33', 'k8s',
        {'namespace': param('namespace'), 'deployment': param('deployment'), 'container': param('container'),
         'image': ('$(tasks.buildah.results.image)', 'Harbor 镜像及不可变摘要'),
         'timeout': ('180s', '滚动发布超时')}, '''
export KUBECONFIG=/workspace/k8s/kubeconfig
kubectl -n "$NAMESPACE" set image "deploy/$DEPLOYMENT" "$CONTAINER=$IMAGE"
kubectl -n "$NAMESPACE" scale "deploy/$DEPLOYMENT" --replicas=1
kubectl -n "$NAMESPACE" rollout status "deploy/$DEPLOYMENT" --timeout="$TIMEOUT"
''')
    pipeline = dict(apiVersion='tekton.dev/v1', kind='Pipeline', metadata=dict(name=NAME, namespace=NS),
                    spec=dict(params=params, workspaces=ws, tasks=graph, results=[
                        dict(name='revision', type='string', value=commit[0]),
                        dict(name='digest', type='string', value='$(tasks.buildah.results.digest)')]))
    claim = dict(accessModes=['ReadWriteOnce'], storageClassName='topolvm',
                 resources=dict(requests=dict(storage='1Gi')))
    volumes = [dict(name='source', volumeClaimTemplate=dict(spec=claim))]
    for k, config in CONFIG.items():
        attrs = {'connector.name': 'java-'+k, 'connector.namespace': NS, 'configuration.names': config}
        volumes.append(dict(name=k, csi=dict(driver='connectors-csi', readOnly=True, volumeAttributes=attrs)))
    volumes.append(dict(name='maven-cache', persistentVolumeClaim=dict(claimName='maven-cache')))
    run = dict(apiVersion='tekton.dev/v1', kind='PipelineRun', metadata=dict(generateName=NAME+'-', namespace=NS),
               spec=dict(pipelineRef=dict(name=NAME), params=[dict(name='git-revision', value=revision)],
                         taskRunTemplate=dict(serviceAccountName='java-ci', podTemplate=dict(
                             nodeSelector={'kubernetes.io/hostname': node})), workspaces=volumes))
    return tasks, pipeline, run


def manifests(*args, **kwargs):
    return resources(*args, **kwargs)[1:]


def run_template(pipeline, run):
    """ACP Run Template for manual builds. Never inherit webhook labels or a pinned SHA."""
    from copy import deepcopy
    sample = deepcopy(run)
    sample['metadata'] = dict(generateName=NAME+'-', namespace=NS)
    sample['spec']['params'] = [dict(name=p['name'], value=p['default'])
                                for p in pipeline['spec']['params']]
    # ACP's Run dialog drops global taskRunTemplate when selecting a template.
    defaults = sample['spec'].pop('taskRunTemplate')
    sample['spec']['taskRunSpecs'] = [
        dict(pipelineTaskName=node['name'], **deepcopy(defaults))
        for node in pipeline['spec']['tasks']]
    labels = {'tekton.dev/pipeline': NAME, LABEL: NAME,
              'triggertemplate.triggers.tekton.dev/usage': 'runtime-config'}
    annotations = {'tekton.dev/description': '从 main 构建并发布 Java 看板，复用五个连接器、Maven 缓存和 java-ci，每次创建独立源码卷。'}
    return dict(apiVersion='triggers.tekton.dev/v1beta1', kind='TriggerTemplate',
                metadata=dict(name=NAME+'-main', namespace=NS, labels=labels, annotations=annotations),
                spec=dict(resourcetemplates=[sample]))
