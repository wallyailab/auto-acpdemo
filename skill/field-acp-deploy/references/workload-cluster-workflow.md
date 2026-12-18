# Workload / Region Cluster Workflow

本流程用于在 ACP Global 创建完成后，通过 YAML/values 创建业务集群。业务集群也可能被用户称为 business cluster、region cluster 或 Workload 集群。

## 适用范围

首版支持：

- kube-ovn overlay；
- IPv4；
- keepalived VIP；
- 所有业务集群节点使用同一组 SSH key；
- 在 Global 集群里创建 CAPI `Cluster`、`UserProvisionedCluster`、`UserProvisionedMachinePool` 和 credential `Secret`。

首版不处理业务集群内插件和 operator。插件、operator 需要等业务集群 Ready 后再创建；Global 已登录 ACP CLI `ac` 时，后续可通过 `ac config use-cluster <workload-name>` 操作业务集群，不必单独获取业务集群 kubeconfig。

## values 入口

优先生成或维护：

```text
workload-cluster/values/values-<workload-name>-<runId>.yaml
```

生成模板和示例分开维护：

```text
workload-cluster/values/workload-cluster-values.template.yaml
workload-cluster/values/workload-cluster-values.example.yaml
```

用户明确要求创建业务集群且参数完整时，直接生成本次执行专用 values，不要询问是否替换参数或是否覆盖 values。`runId` 来自同一次 Global/OS 适配流程，或按 `<slug>-<YYYYMMDD-HHMMSS>-<4hex>` 新生成；output/state 路径也应带同一个 runId。

## 必填信息

| 类别 | 字段 |
|---|---|
| 集群 | `cluster.name`、`cluster.displayName` |
| Global 执行端 | `global.backend`、`global.applyMode`；默认 `kubectl`，也可用 `backend: ac`；SSH 模式下需要 `global.host.*`，kubectl backend 还需要 `global.kubeconfig` |
| registry | `registry.address`；默认启用 `registry.fromGlobalSecret.*` 从当前 Global 的 `cpaas-system/registry-admin` Secret 实时读取用户名和密码；`registry.username/password` 只作离线兜底 |
| 版本 | `version.kubernetes`、`version.cri`；部署场景使用 `workload.version.policy: same-as-global`，从 ACP profile 的 `kubernetes.global` 继承动态版本及仓库策略，不在 profile 或场景中写死具体版本 |
| 网络 | `network.podCIDR`、`network.serviceCIDR`、`network.joinCIDR`、`network.device`；`network.device` 默认留空，使用节点默认路由网卡，只有明确指定时才填写具体网卡 |
| API VIP | `apiServer.endpoint`、`apiServer.keepalived.vip`、`apiServer.keepalived.vrid` |
| SSH | `ssh.username`、`ssh.keyFile` |
| 节点前置依赖 | `nodePreflight.enabled` 默认 `true`；`nodePreflight.requiredCommands` 默认包含 `iptables` 和 `tar`，apply 前会在所有业务节点检查/安装 |
| 节点 | `nodes.controlPlanes`、`nodes.workers` |

业务集群名称不能是 `global`。`global` 固定保留给首个 ACP Global 集群。

keepalived `apiServer.keepalived.vrid` 默认从 `136` 开始，避免和 Global 默认 `137` 相同。同一二层网络里 keepalived VRID 不能重复；如果创建多个业务集群且都使用自建 VIP，必须给每个业务集群分配不同 VRID，例如 `136`、`135`、`134` 递减。

不启用自建 VIP 时，仍要生成 CRD 必填的 `spec.ha`，使用 `apiServer.keepalived.enabled: false`、`apiServer.keepalived.type: external`、`apiServer.keepalived.vrid: 0`。

Global 已完成 `ac login` 时，业务集群创建 values 可以使用：

```yaml
global:
  backend: ac
  ac:
    binary: /usr/bin/ac
    session: apitest
    cluster: global
```

工具会在 Global 节点执行 `ac apply/get` 创建和验证 CAPI / UserProvisionedCluster 资源。

## 执行

从 `tools/acp-deploy-cli/` 执行。

只生成 manifest：

```bash
python3 workload-cluster/workload_cluster.py \
  --values workload-cluster/values/values-<workload-name>-<runId>.yaml \
  --step render
```

创建前 server dry-run：

```bash
python3 workload-cluster/workload_cluster.py \
  --values workload-cluster/values/values-<workload-name>-<runId>.yaml \
  --step dry-run
```

真实创建业务集群：

```bash
python3 workload-cluster/workload_cluster.py \
  --values workload-cluster/values/values-<workload-name>-<runId>.yaml \
  --step all \
  --yes
```

`apply` / `all` 会修改 Global 集群，并会先通过 SSH 在所有业务集群节点检查/安装 `nodePreflight.requiredCommands`（默认包含 `iptables` 和 `tar`）；用户明确要求创建业务集群且参数完整时，可以直接执行 `--yes`，不做逐阶段确认。

如果 `Cluster` 长时间不 Ready，且 `get cls <workload-name> -o yaml` 看到后台安装进程一直在等待包解析，优先检查业务节点是否缺少 `tar`；正常流程应由 `preflight-nodes` 阶段提前发现或安装。

## Secrets 处理

完整 manifest 包含：

- registry username/password；
- SSH privateKey；
- SSH username。

业务集群创建前应从本次 Global 的 `registry-admin` Secret 拿最新 registry 凭据；多套 ACP 的 registry 密码不同，不要把某套环境的密码写成共享默认值。终端只输出脱敏 manifest。完整 manifest 只写入 `output.manifestFile`，默认权限 `0600`，不要提交或发送到公共渠道。

## 验证

`--step all` 会等待并验证：

- `clusters.cluster.x-k8s.io/<name>` 存在并 Ready；
- `userprovisionedclusters.infrastructure.cluster.x-k8s.io/<name>` 存在；
- master `UserProvisionedMachinePool` 存在；
- worker `UserProvisionedMachinePool` 在配置 worker 时存在。

如果 `Cluster` 长时间不 Ready，先查看：

```bash
kubectl -n cpaas-system get clusters.cluster.x-k8s.io <name> -o yaml
kubectl -n cpaas-system get userprovisionedclusters.infrastructure.cluster.x-k8s.io <name> -o yaml
kubectl -n cpaas-system get userprovisionedmachinepools.infrastructure.cluster.x-k8s.io <name>-pool-master -o yaml
```
