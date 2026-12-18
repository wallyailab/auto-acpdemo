# Cluster Extensions Workflow

本文件用于在已有 ACP Global / Workload / Region 集群上安装集群插件和 Operator。

## 适用范围

用户说以下需求时使用本流程：

- 给 Global / Workload / Region 集群安装集群插件；
- 安装 Operator；
- 推送扩展包；
- 通过 YAML 安装 Cluster Plugin / Operator。

首版只支持：

- Cluster Plugin：创建 `cluster.alauda.io/v1alpha1` `ModuleInfo`；
- Operator：创建 `Namespace` + `operators.coreos.com/v1alpha1` `Subscription`。

不支持 Helm Chart、CatalogSource 管理、Operator 业务 CR 生成。

## 官方 YAML 安装模型

### Cluster Plugin

Cluster Plugin 通过 YAML 安装时，创建的是 `ModuleInfo`：

```yaml
apiVersion: cluster.alauda.io/v1alpha1
kind: ModuleInfo
metadata:
  labels:
    cpaas.io/cluster-name: <target-cluster-name>
    cpaas.io/module-name: <plugin-name>
    cpaas.io/module-type: plugin
  name: <temporary-name>
spec:
  config: {}
  version: <plugin-version>
```

注意：

- `ModuleInfo` 必须 apply 到 Global 集群；
- 目标集群通过 `metadata.labels.cpaas.io/cluster-name` 指定；
- `metadata.name` 是临时名，平台可能改名，验证时必须按 label 查询。

### Operator

Operator 通过 YAML 安装时，创建 `Namespace` 和 `Subscription`：

```yaml
apiVersion: v1
kind: Namespace
metadata:
  name: <operator-namespace>
---
apiVersion: operators.coreos.com/v1alpha1
kind: Subscription
metadata:
  annotations:
    cpaas.io/target-namespaces: ""
  name: <subscription-name>
  namespace: <operator-namespace>
spec:
  channel: stable
  installPlanApproval: Manual
  name: <package-name>
  source: platform
  sourceNamespace: cpaas-system
  startingCSV: <csv-name>
```

注意：

- Operator YAML 必须 apply 到实际运行 Operator 的目标集群；默认使用目标 kubeconfig，也可用 Global 节点 `ac` backend 切换目标集群；
- Workload/Region 目标不能误 apply 到 Global；
- Manual 模式可由工具在 `all --yes` 流程里自动审批 InstallPlan。

## violet 工具规则

官方 `violet` 用于把 Marketplace 下载的 Operator / Cluster Plugin / Helm Chart 包上传到平台。上传过程包括解析扩展包、推送镜像到 registry，并在平台创建 `Artifact` / `ArtifactVersion` 资源。

先执行 `violet version`。4.4 流程最低版本为 v4.2.13。缺失或版本过低时，从[内网工具目录](https://packages.invalid/?bucket=example-bucket&prefix=violet%2F)查找 Linux amd64 版本。新二进制版本检查通过后才替换。禁止通过公网补装。按 [ACP 4.4 上传步骤](https://docs.alauda.io/container_platform/4.4/extend/upload_package.html)先运行 `violet show <安装包> --all` 检查关联镜像，再完整执行 `violet push`。

本 skill 的自动化约定：`violet` 固定安装并运行在 Global 节点。`push/all --yes` 时，如果 Global 节点缺少 `/usr/bin/violet`，工具会通过 Global SSH 下载并安装。扩展包 `packagePath` 默认表示 Global 节点上的文件路径；如果配置了 `violet.workingDirectory`，可以写相对文件名。

安装前需要先在 Global 节点获取并推送扩展包。标准链路是：

```bash
/usr/bin/violet ac login --ac-url https://catalog.invalid --account "$AC_ACCOUNT" --username "$AC_USERNAME" --password "$AC_PASSWORD"
/usr/bin/violet ac packages --arch=amd64 --platformVersion=<ACP version>
/usr/bin/violet ac download-app --arch=amd64 --platformVersion=<ACP version> --appID=<app-id> --appVersion=<app-version>
/usr/bin/violet push <downloaded-package> ...
```

Marketplace 下载是兼容回退路径：仅当用户没有精确 packagePath 且明确允许该回退时，工具才执行 `violet ac` 下载链路；能力驱动流程优先使用内网包解析器。

| 类型 | violet push 目标 |
|---|---|
| Cluster Plugin | 不传 `--clusters`；平台按插件 affinity 分发；即使传入也会被忽略 |
| Operator 到 Global | 不传 `--clusters` |
| Operator 到 Workload/Region | 必须传 `--clusters <target-cluster>` |

Operator 推送到非默认 CatalogSource 时，`violet push` 需要传 `--target-catalog-source <catalog-source>`，应与 `Subscription.spec.source` 保持一致。

认证信息不要写入 values 明文。使用环境变量：

```yaml
platform:
  url: https://console.example.com
  tokenEnv: ACP_PLATFORM_TOKEN
  usernameEnv: ACP_PLATFORM_USERNAME
  passwordEnv: ACP_PLATFORM_PASSWORD
registry:
  address: 10.0.0.10:11443
  usernameEnv: ACP_REGISTRY_USERNAME
  passwordEnv: ACP_REGISTRY_PASSWORD
```

`registry.address` 会转换为 `--dest-repo`。只有配置了 `--dest-repo` 时，才必须提供 registry 用户名/密码或 `registry.noAuth: true`。

## Values 入口

优先维护：

```text
cluster-extensions/values/values-extensions-<runId>.yaml
```

公共 values 模板和示例分开维护：

```text
cluster-extensions/values/cluster-extensions-values.template.yaml
cluster-extensions/values/cluster-extensions-values.example.yaml
```

扩展组件目录统一记录功能、组件、类型和依赖关系：

```text
cluster-extensions/catalog/extensions.yaml
```

扩展模板按资源类型分目录保存：

```text
cluster-extensions/templates/cluster-plugins/<plugin-name>.yaml
cluster-extensions/templates/operators/<operator-name>.yaml
```

所有新 Demo 都按 SKILL.md 的统一扩展规则执行。4.4 新装日志按 [日志文档](https://docs.alauda.io/logging-service/4.4/install/) 在 Global 安装 log-api，在存储集群安装 log-storage-operator。准备 Kafka、ClickHouse 或 OpenSearch 及连接 Secret，创建 PlatformLogForward/platform-default，Ready 后再安装 logagent。采集端使用 Standard 和 crossClusterDependency.logstorage，确认对应 ModuleConfig 存在。旧 logclickhouse 和 logcenter 仅用于升级。监控按 [监控文档](https://docs.alauda.io/container_platform/4.4/observability/monitor/install_monitor.html) 选择 prometheus 或 victoriametrics。

启用 `backend: ac` 时，工具先在 Global 节点执行 `ac config sync`，补齐 `ac login` 后新增的业务集群，再执行 `ac config use-session apitest && ac config use-cluster <cluster>` 后 apply/get。由于 `ac config use-cluster` 会修改当前 session 的全局上下文，扩展包 push 和资源 apply 固定串行执行；`all` 流程会先下载/推送并解析版本，再逐个 apply，全部 apply 完后再统一 wait/verify。

关键字段：

| 字段 | 说明 |
|---|---|
| `global` | Global kubeconfig/SSH 访问；用于 plugin apply 和 verify；支持 `backend: kubectl` 或 `backend: ac` |
| `targetClusters[]` | Operator 目标集群访问方式；默认 kubeconfig，启用 `backend: ac` 时先 `ac config sync`，再复用 Global 节点 `ac` session 切换目标集群 |
| `violet.runMode` | 默认 `global-ssh`，表示通过 Global SSH 在 Global 节点执行 `/usr/bin/violet` |
| `violet.install.*` | Global 节点 violet 下载地址、安装路径和是否强制重装 |
| `violet.workingDirectory` | Global 节点上的扩展包目录；相对 `packagePath` 基于此目录解析 |
| `violet.ac.*` | AC 下载认证和默认查询参数；默认从本地 `AC_ACCOUNT` / `AC_USERNAME` / `AC_PASSWORD` 读取并在 Global 节点执行账号密码登录，`arch=amd64`、`platformVersion=<ACP version>` |
| `extensions.plugins[].package` | `violet ac download-app` 的 `appID` 或 `scenario`；`package.appVersion` 默认由 `violet ac packages` 解析，显式启用 Marketplace 回退且 `packagePath` 为空时下载 |
| `extensions.operators[].package` | Operator 扩展包下载参数；下载后继续 `violet push`；默认再 apply `Subscription`，但 `clickhouse-operator` 等 upload-prerequisite 需设置 `apply.enabled=false`，只上传包 |
| `extensions.plugins[]` | Cluster Plugin 安装项 |
| `extensions.operators[]` | Operator 安装项 |
| `storage.nfs.preflight.required` | NFS 参数完整性要求；不等同于阻塞插件 Ready |
| `storage.nfs.preflight.blockReady` | 默认 `false`；只有显式为 `true` 时，NFS driver / StorageClass 检查失败才阻塞 `wait/verify` |
| `output.*` | manifest、脱敏 manifest、state 输出路径；真实执行路径应带同一个 runId |

## 执行

从 `tools/acp-deploy-cli/` 执行。

只渲染 manifest：

```bash
python3 cluster-extensions/cluster_extensions.py \
  --values cluster-extensions/values/values-extensions-<runId>.yaml \
  --step render
```

server dry-run，不执行 `violet push`，不创建资源：

```bash
python3 cluster-extensions/cluster_extensions.py \
  --values cluster-extensions/values/values-extensions-<runId>.yaml \
  --step dry-run
```

真实推送并安装：

```bash
python3 cluster-extensions/cluster_extensions.py \
  --values cluster-extensions/values/values-extensions-<runId>.yaml \
  --step all \
  --yes
```

## 安全规则

- `push`、`apply`、`all` 有副作用，必须显式 `--yes`；`push/all` 也允许在 Global 节点安装 `/usr/bin/violet`；
- 用户明确要求安装插件/operator 且参数完整时，可以直接生成本次执行专用 values 并执行 `--step all --yes`；
- 不输出 AC token、平台 token、平台密码、registry 密码、kubeconfig 内容；`backend: ac` 只保存 `ac` 路径、session、cluster 名和是否 sync；
- 完整 manifest 和 state 只写入 git 忽略目录；
- `dry-run` 不执行 `violet push`，保证无副作用。

## 验证与排障

Cluster Plugin：

```bash
kubectl --kubeconfig <global-kubeconfig> get moduleinfo \
  -l cpaas.io/cluster-name=<target>,cpaas.io/module-name=<plugin>,cpaas.io/module-type=plugin \
  -o yaml
```

Operator：

```bash
kubectl --kubeconfig <target-kubeconfig> -n <namespace> get subscription <subscription-name> -o yaml
kubectl --kubeconfig <target-kubeconfig> -n <namespace> get installplan
kubectl --kubeconfig <target-kubeconfig> -n <namespace> get csv
kubectl --kubeconfig <target-kubeconfig> -n <namespace> get pods
```

常见问题：

| 问题 | 排查 |
|---|---|
| package 未推送 | 检查 `violet push` 输出和平台扩展包列表 |
| Operator channel 不存在 | 查询目标集群 `packagemanifest` |
| startingCSV 不存在 | 查询目标集群 `packagemanifest.status.channels` |
| Manual InstallPlan 未审批 | 检查 InstallPlan `spec.approved` |
| 镜像拉取失败 | 检查 operator pod events 和 registry 凭据 |
| plugin 未 Ready | 在 Global 按 label 查询 `ModuleInfo` status |
