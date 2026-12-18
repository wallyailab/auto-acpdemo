# workload-cluster

`workload-cluster` 用于在已创建好的 ACP Global 集群里创建业务集群，也兼容文档里的 business cluster / region cluster 叫法。

它读取结构化 values，生成以下 Kubernetes 资源，并通过 `kubectl apply` 或 Global 节点上的 `ac apply` 提交到 Global 集群：

- registry credential `Secret`；
- CAPI `Cluster`；
- master `UserProvisionedMachinePool`；
- worker `UserProvisionedMachinePool`；
- node SSH credential `Secret`；
- `UserProvisionedCluster`。

首版按 `4.1.x-yaml-create-region-cluster.md` 参考实现，支持 kube-ovn overlay、IPv4、keepalived VIP、同一 SSH key 登录节点。

## 运行方式

从 `workload-cluster/values/workload-cluster-values.template.yaml` 复制生成 `values-<workload-name>-<runId>.yaml`，参考同目录 `workload-cluster-values.example.yaml` 的具体填写方式，补齐 registry、VIP、CIDR 和节点信息，并让 output/state 路径带同一个 runId。部署场景使用 `workload.version.policy: same-as-global`，从 ACP profile 的 `kubernetes.global` 继承 `latest` 及对应仓库策略，确保 Workload 与 Global 使用同一动态版本来源，不写入固定版本。然后从 `tools/acp-deploy-cli/` 目录执行：

```bash
python3 workload-cluster/workload_cluster.py \
  --values workload-cluster/values/values-workload-1-<runId>.yaml \
  --step render
```

只做 server dry-run：

```bash
python3 workload-cluster/workload_cluster.py \
  --values workload-cluster/values/values-workload-1-<runId>.yaml \
  --step dry-run
```

真实创建业务集群：

```bash
python3 workload-cluster/workload_cluster.py \
  --values workload-cluster/values/values-workload-1-<runId>.yaml \
  --step all \
  --yes \
  --state-file workload-cluster/state/workload-1-state.json \
  --result-file workload-cluster/state/workload-1-result.json
```

## step

| step | 作用 |
|---|---|
| `render` | 只生成 manifest 和脱敏 manifest，不访问 Global 集群 |
| `dry-run` | 通过配置的 backend 执行 `apply --dry-run=server -f -`，并打印业务节点依赖命令预检查计划 |
| `apply` | 先通过 SSH 在所有业务集群节点检查/安装 `nodePreflight.requiredCommands`，再通过配置的 backend 执行 `apply -f -` |
| `wait` | 等待 CAPI `Cluster` Ready |
| `verify` | 只读检查 CAPI `Cluster` / `UserProvisionedCluster` / machine pools |
| `all` | `dry-run` → `preflight-nodes` → `apply` → `wait` → `verify` |

`apply` 和 `all` 会修改 Global 集群，并会在业务集群节点上安装缺失的前置命令，必须显式传 `--yes`。

## 业务节点前置依赖

创建业务集群前，工具默认会通过 `ssh.keyFile` 登录 `nodes.controlPlanes` 和 `nodes.workers` 中的所有节点，检查并安装 `iptables` 和 `tar`。`tar` 缺失时，后台安装包解析会一直等待，`Cluster` 长时间不会 Ready。

```yaml
nodePreflight:
  enabled: true
  requiredCommands:
    - iptables
    - tar
```

只有确认节点已满足依赖、且不希望工具修改节点系统包时，才设置 `nodePreflight.enabled=false`。

## Global 访问 backend

默认通过 SSH 到 Global / installer host 上执行 kubectl：

```yaml
global:
  backend: kubectl
  applyMode: ssh
  kubectl: kubectl
  kubeconfig: /root/.kube/config
  host:
    ip: 10.0.0.10
    username: root
    port: 22
    keyFile: ~/.ssh/id_rsa
```

如果本地已有 kubeconfig，可以改成：

```yaml
global:
  backend: kubectl
  applyMode: local
  kubectl: kubectl
  kubeconfig: /path/to/global-kubeconfig
```

Global 已完成 ACP CLI 登录后，也可以使用 `ac` backend，不再依赖额外的业务集群 kubeconfig：

```yaml
global:
  backend: ac
  host:
    ip: 10.0.0.10
    username: root
    port: 22
    keyFile: ~/.ssh/id_rsa
  ac:
    binary: /usr/bin/ac
    session: apitest
    cluster: global
```

工具会在 Global 节点执行 `ac config use-session apitest && ac config use-cluster global && ac apply/get`。业务集群 Ready 后，如果使用 `backend: ac`，工具会自动执行一次 `ac config sync`，把新业务集群补充到 Global 节点的 `~/.kube/config`，供后续插件 / Operator 安装切换目标集群使用。

## keepalived VRID

业务集群 `apiServer.keepalived.vrid` 默认使用 `136`，不要默认沿用 Global 的 `137`。如果业务集群和 Global 节点在同一二层网络，keepalived VRID 相同会冲突。

多个业务集群都使用自建 VIP 时，每个业务集群必须使用不同 VRID，例如 `136`、`135`、`134` 递减。

如果不启用自建 VIP，`UserProvisionedCluster.spec.ha` 仍是 CRD 必填字段，应设置 `apiServer.keepalived.enabled: false`、`apiServer.keepalived.type: external`、`apiServer.keepalived.vrid: 0`，并把 `apiServer.endpoint` / `apiServer.keepalived.vip` 指向外部入口地址或单节点测试地址。

## 状态与结果

- `--state-file` 可覆盖状态文件；不传时优先使用 `output.stateFile`，再 fallback 到 `workload-cluster/state/<cluster>-state.json`。
- `--result-file` 写入机器可读 RESULT_JSON。
- `wait` 超时时会把最后一次 CAPI / UserProvisionedCluster / machine pool 观测写入 `stages.wait.lastObservation`。

## Secrets 处理

生成的完整 manifest 包含 registry password 和 SSH privateKey，只写入 `output.manifestFile`，默认权限为 `0600`，不要提交或发送到公共渠道。

终端默认只输出脱敏 manifest：

```yaml
output:
  manifestFile: workload-cluster/output/workload-1-manifest.yaml
  redactedManifestFile: workload-cluster/output/workload-1-manifest.redacted.yaml
```

## 后续阶段

插件和 Operator 等后置扩展安装由 `cluster-extensions/cluster_extensions.py` 处理。业务集群创建完成后，Cluster Plugin 通过 Global 上的 `ModuleInfo` 安装到目标集群，Operator 通过目标集群内的 OLM `Subscription` 安装；如已使用 `ac` 登录，可以由 `cluster-extensions` 的 `backend: ac` 先执行 `ac config sync`，再切换到目标集群执行 apply/get，无需单独获取业务集群 kubeconfig。
