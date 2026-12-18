# Cluster Extensions Tool

`cluster-extensions` 用于在已有 ACP Global / Workload / Region 集群上安装集群插件和 Operator。

首版支持：

- 在 Global 节点执行 `violet ac login → violet ac packages → violet ac download-app` 下载扩展包；
- 使用 `violet push` 推送 Cluster Plugin / Operator 扩展包；
- 为 Cluster Plugin 渲染并创建 `ModuleInfo`；
- 为 Operator 渲染并创建 `Namespace` + OLM `Subscription`；
- 按目标集群通过 kubeconfig 或 Global 节点 ACP CLI `ac` 执行 server dry-run、apply、wait、verify；
- 输出完整 manifest、脱敏 manifest 和 state。

不支持 Helm Chart、CatalogSource 管理、Operator 业务 CR 生成。

## 关键规则

Cluster Plugin 和 Operator 都是集群扩展，但 YAML 安装目标不同：

| 类型 | violet push | YAML apply | 目标选择 |
|---|---|---|---|
| Cluster Plugin | 不传 `--clusters` | Global 集群 | `ModuleInfo.metadata.labels.cpaas.io/cluster-name` |
| Operator | workload/region 目标传 `--clusters <cluster>` | 实际目标集群 kubeconfig 或 `ac` 目标集群 | `operators[].targetCluster` |

因此工具会按 apply target 分组执行：plugin 的 `ModuleInfo` 永远 apply 到 `global`，operator 的 `Subscription` apply 到对应 `targetClusters[]`。默认使用 `kubectl`；启用 `backend: ac` 时在 Global 节点复用 `apitest` session 切换目标集群。少数组件是 package-only operator 前置包，例如 `clickhouse-operator`，应放在 `extensions.operators[]` 并设置 `apply.enabled=false`：工具只下载/推送包，不渲染 `ModuleInfo`，也不创建 `Subscription`。

## ACP CLI backend

`global.backend` 和 `targetClusters[].backend` 支持 `kubectl` / `ac`。默认仍为 `kubectl`。当 Global 已完成 `ac login` 时，可以启用 `backend: ac`，让所有 apply/get 都在 Global 节点执行：

```yaml
global:
  backend: ac
  host:
    ip: 10.0.0.10
    username: root
    keyFile: ~/.ssh/id_rsa
  ac:
    binary: /usr/bin/ac
    session: apitest
    cluster: global

targetClusters:
  - name: workload-1
    backend: ac
    ac:
      cluster: workload-1
      syncBeforeUseCluster: true
```

使用 `backend: ac` 时，工具会先执行 `ac config sync`，避免 `ac login` 早于业务集群创建导致 `~/.kube/config` 中缺少目标集群；随后再执行 `ac config use-cluster`。`use-cluster` 会修改当前 session 的全局上下文，因此 apply 固定串行执行，全部 apply 完后再统一 wait/verify。

## violet 安装与执行位置

官方 `violet` 用于把 Marketplace 下载的 Operator / Cluster Plugin / Helm Chart 包上传到平台，过程包括解析包信息、推送镜像到 registry、在平台创建 `Artifact` / `ArtifactVersion` 资源。

本工具默认把 `violet` 固定安装并运行在 Global 节点：

```yaml
violet:
  runMode: global-ssh
  binary: /usr/bin/violet
  workingDirectory: /root/acp-extensions
  install:
    enabled: true
    url: https://packages.invalid/example-bucket/violet/latest/violet_linux_amd64?download=1
    path: /usr/bin/violet
    force: false
```

`push/all --yes` 时，如果 Global 节点上没有可执行的 `/usr/bin/violet`，工具会通过 Global SSH 下载并安装。此时 `extensions.*[].packagePath` 表示 Global 节点上的包路径；如果配置了 `violet.workingDirectory`，可以写相对文件名，例如 `example-operator.tgz`。

扩展包下载也固定在 Global 节点完成。启用 `violet.ac.enabled=true` 且某个扩展 `packagePath` 为空时，工具会先执行：

```bash
/usr/bin/violet ac login --ac-url https://catalog.invalid --account "$AC_ACCOUNT" --username "$AC_USERNAME" --password "$AC_PASSWORD"
/usr/bin/violet ac packages --arch=amd64 --platformVersion=<ACP version>
/usr/bin/violet ac download-app --arch=amd64 --platformVersion=<ACP version> --appID=<app-id> --appVersion=<resolved-app-version>
```

`<resolved-app-version>` 由 `violet ac packages` 查询结果解析；只有用户或 profile 显式覆盖时才直接使用配置值。如果扩展配置了 `package.scenario`，下载命令改用 `--scenario=<scenario>`。下载完成后，工具会在 Global 节点工作目录中识别新增包文件，并继续执行 `violet push`。

如需兼容本地执行，可显式设置 `violet.runMode: local`，此时 `packagePath` 才按本机路径校验；自动 `violet ac download-app` 不支持本地模式。

## 内置扩展模板

公共运行参数使用：

```text
cluster-extensions/values/cluster-extensions-values.example.yaml
```

扩展组件目录记录功能、组件、类型、依赖和推荐方案：

```text
cluster-extensions/catalog/extensions.yaml
```

插件和 Operator 参数片段按类型存放：

```text
cluster-extensions/templates/cluster-plugins/<plugin-name>.yaml
cluster-extensions/templates/operators/<operator-name>.yaml
```

安装某个功能能力时，先查 catalog 的 `features[]` 和 `components[]`，再复制对应类型目录下的模板片段。

VictoriaMetrics Cluster Plugin 模板：

```text
cluster-extensions/templates/cluster-plugins/victoriametrics.yaml
```

NFS CSI Cluster Plugin 模板：

```text
cluster-extensions/templates/cluster-plugins/nfs.yaml
```

使用时复制公共 values 示例为 `values-extensions-<runId>.yaml`，再按 catalog 把对应类型目录下的模板片段复制到 `extensions.plugins[]` 或 `extensions.operators[]`。

## NFS CSI 前置要求

`nfs` Cluster Plugin 只负责把 `nfs.csi.k8s.io` CSI driver 安装到目标业务集群。它不会自动创建 NFS server，也不能单独保证 PVC 可绑定。

使用 NFS CSI 时，`cluster-extensions` values 需要同时声明 `storage.nfs`：

```yaml
storage:
  nfs:
    enabled: true
    targetCluster: workload-1
    server:
      mode: existing
      address: 10.0.0.20
      path: /nfs_data/int
    storageClass:
      create: true
      name: nfs-csi
      provisioner: nfs.csi.k8s.io
      protocolVersion: "4.1"
      mountOptions:
        - nfsvers=4.1
    preflight:
      required: true
      blockReady: false
      verifyDriver: true
      verifyStorageClass: true
```

要求：

- `server.address/path` 指向一个业务集群节点可访问的 NFS export；如果使用业务集群 master 自建 NFS server，必须先在该机器安装并 export 目录，工具不会自动改机器；
- `storageClass.create=true` 时，工具会在目标集群渲染并 apply 一个 `StorageClass`，provisioner 为 `nfs.csi.k8s.io`，参数使用 `server/share`；
- `storageClass.create=false` 时，`verify/wait/all` 会校验同名 StorageClass 已存在且 provisioner 匹配；
- `required=true` 只要求 NFS 参数完整；`storagePreflight/nfs` 默认作为非阻塞告警输出，不会让已经 Ready 的插件继续等待；只有显式设置 `blockReady=true` 时，driver 或 StorageClass 检查失败才会阻塞 Ready；
- 后续 Ares API 自动化测试需要使用同一组 `NFS_SERVER_IP` / `NFS_SERVER_PATH`，避免测试容器默认到不可达地址。

## 运行方式

从 `tools/acp-deploy-cli/` 作为工作目录执行：

```bash
python3 cluster-extensions/cluster_extensions.py \
  --values cluster-extensions/values/values-extensions-<runId>.yaml \
  --step render
```

真实推送并安装：

```bash
python3 cluster-extensions/cluster_extensions.py \
  --values cluster-extensions/values/values-extensions-<runId>.yaml \
  --step all \
  --yes
```

## Steps

| Step | 行为 |
|---|---|
| `render` | 只生成完整 manifest、脱敏 manifest、state 初始摘要；如配置 `storage.nfs.storageClass.create=true`，同时渲染 NFS StorageClass |
| `push` | 确保 Global 节点存在 `violet`；如配置了显式 Marketplace 回退，则在 Global 节点执行 `violet ac login/packages/download-app`；能力驱动流程应先用精确 `packagePath`，然后调用 `violet push`，需要 `--yes` |
| `dry-run` | 对每个 apply target 通过 kubectl 或 ac 执行 `apply --dry-run=server -f -`，不 push |
| `apply` | 对每个 apply target 通过 kubectl 或 ac 执行真实 `apply -f -`，需要 `--yes` |
| `wait` | 等待已有插件/Operator Ready；NFS 场景会输出 driver 和 StorageClass 检查结果，但默认不因该检查失败阻塞等待；不自动审批 InstallPlan |
| `verify` | 只读验证插件/Operator 状态；NFS 场景同时输出 `storagePreflight/nfs`，非阻塞失败会进入 `warnings` |
| `all` | `push → render → dry-run → apply → wait → verify`，需要 `--yes` |

## 认证与敏感信息

`violet` 认证信息通过环境变量传入，values 中只保存环境变量名：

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

`registry.address` 对应 `violet push --dest-repo`；只有显式指定 `address` 时才需要 registry 认证信息或 `registry.noAuth: true`。

`violet ac` 下载认证默认从本地环境变量读取账号密码，并通过 SSH 在 Global 节点执行登录：

```yaml
violet:
  ac:
    enabled: true
    url: https://catalog.invalid
    accessTokenEnv: ""
    accountEnv: AC_ACCOUNT
    usernameEnv: AC_USERNAME
    passwordEnv: AC_PASSWORD
    arch: amd64
    platformVersion: v4.3.1
```

values 只保存环境变量名，不保存明文账号密码。

不要把 AC token、平台 token、平台密码、registry 密码、kubeconfig 内容写进 values。`backend: ac` 只保存 session/cluster 名和 `ac` 路径，不保存登录 token；工具会对命令、输出、state 和脱敏 manifest 做敏感字段脱敏。

## 输出文件

```yaml
output:
  manifestFile: cluster-extensions/output/workload-1-extensions-manifest.yaml
  redactedManifestFile: cluster-extensions/output/workload-1-extensions-manifest.redacted.yaml
  stateFile: cluster-extensions/state/workload-1-extensions-state.json
```

完整 manifest 可能包含敏感配置，只写入 git 忽略目录，默认权限尽量设置为 `0600`。

## 验证逻辑

Cluster Plugin：

- 在 Global 集群查询 `moduleinfo`；
- 使用 label selector，不依赖 `metadata.name`：
  - `cpaas.io/cluster-name=<target>`
  - `cpaas.io/module-name=<plugin>`
  - `cpaas.io/module-type=plugin`
- 优先看 Ready/Installed/Completed/Available conditions。

Operator：

- 在目标集群查询 `Subscription`；
- Manual 且 `approveInstallPlan: true` 时，`all --yes` 流程会自动审批 InstallPlan；
- 查询 InstallPlan 是否 `Complete`；
- 查询 CSV 是否 `Succeeded`；
- 可选检查 operator pod。

NFS CSI：

- NFS 插件仍按 Cluster Plugin 逻辑验证 `ModuleInfo` Ready；
- `storage.nfs.preflight.verifyDriver=true` 时，在目标集群查询 `csidriver nfs.csi.k8s.io`；
- `storage.nfs.preflight.verifyStorageClass=true` 时，在目标集群查询 `storageclass <name>` 并校验 provisioner；
- `storage.nfs.server.address/path` 作为必填前置参数写入 state，便于 API 自动化测试复用；工具不读取或修改 NFS server 内容。