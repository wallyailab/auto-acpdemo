# Deployment Workflow

以下流程用于真实创建 ACP Global。所有命令默认从 skill 根目录下的 `tools/acp-deploy-cli/` 执行。

## 0. 使用人前置准备

所有 ACP 部署场景的前置准备一致。使用人只需要准备确定参数和本地环境，后续创建云主机、部署 ACP、创建业务集群和安装插件由 AI 执行。

1. 在云平台导入或准备操作系统镜像。给镜像名称或 ID 均可：AI 会先查 `instance-manager/image-catalog.json` 的 `imageName` / `aliases` 映射；命中则使用 catalog 中的 `imageID` / `imageType`；未命中且未明确私有镜像时按公共镜像处理（公共镜像 name 与 ID 一致）；只有明确私有镜像但 catalog 未命中时才需要提供 imageID 或补充映射。
2. 在启动 Claude Code 前配置本地环境变量：`CTYUN_RELAY_AK` / `CTYUN_RELAY_SK` 用于创建云主机。只有选择 Marketplace `violet ac` 下载模式且未提供精确包路径时，才需要 `AC_ACCOUNT` / `AC_USERNAME` / `AC_PASSWORD`。
3. 确认 `~/.ssh/id_rsa` / `~/.ssh/id_rsa.pub` 存在；创建云主机时注入公钥，后续部署使用私钥。
4. 用自然语言触发，例如：

   ```text
   创建 ACP 4.4.2 集群
   使用内置场景 quick-create-global：ACP v4.3.1
   使用内置场景 quick-create-acp：ACP v4.3.1
   ```

确认本地还有：

- Python 3；
- PyYAML：`python3 -m pip install pyyaml`；
- SSH/SCP 可访问目标节点；
- 远端 Agent 能访问 ctyun 内网仓库和 ACP CLI `ac` 下载地址；默认从 ctyun ZOS 目录发现并下载精确小版本 x86 installer/core 包，并在 Global 安装完成后登录 `ac` 生成 API 测试 token。只有显式选择 `violet-ac` 兼容模式时才需要访问 AC/violet。

进入工具目录：

```bash
cd tools/acp-deploy-cli
```

## 快速创建与常用插件环境流程

### 精准选择场景

新建或部署 ACP 先读 `scenarios/catalog.yaml`。以下格式可显式选择场景。

```text
使用内置场景 <scenarioKey>：...
场景 <scenarioKey>：...
使用自定义场景：...
```

先读场景目录。未指定场景时默认使用 `quick-create-democluster`。显式指定的场景优先，未知或冲突的场景需澄清。缺少完整版本时询问版本。个人配额为 48 核、96 GiB 内存、600 GiB 磁盘。默认 Global 包含 1 台 12C24G Master 和 4 台 8C16G Worker。每台系统盘 50 GiB。ACP 4.5 以下每台数据盘 70 GiB，Installer 使用 Master。4.5 起增加 1 台 4C8G 独立 Registry 作为 Installer 主机，全部 6 台的数据盘均为 50 GiB。两种方案都用满磁盘配额，创建前核对账号剩余量。

所有场景选择 profile 时，先去掉 ACP 完整版本可选的前导 `v`，再取数字版本前两段作为 `major.minor` 系列。例如 `4.0.1` 和 `4.0.12` 都读取 `profiles/acp/4.0.yaml`；读取后用完整版本展开 profile 中的 `<acpVersion>` / `v<acpVersion>`，因此 installer 包名和平台版本仍精确到补丁版本。系列 profile 不存在时停止，不跨系列回退。

通用快速 ACP 场景读取：

```text
scenarios/quick-create-democluster.yaml
scenarios/quick-create-acp.yaml
profiles/acp/<major>.<minor>.yaml
instance-manager/image-catalog.json
```

该场景默认 OS 按 ACP 版本策略选择（4.4 以下 Kylin V10 SP3，4.4+ Kylin V11），并使用以下测试拓扑：

| 分组 | 数量 | 规格 | 系统盘 | 数据盘 |
|---|---:|---|---:|---:|
| Global master | 1 | 16C32G | 50G | 无 |
| Workload master | 1 | 8C16G | 50G | 1×50G |
| Workload worker | 3 | 8C16G | 50G | 1×50G |

Global 和 Workload 均为单 master，不提供高可用 VIP。Global endpoint、Console `clusterHA/platformDomain` 和 installer host 使用 Global master IP；Workload API endpoint 使用 Workload master IP，keepalived 关闭，`vrid: 0`、`type: external`。场景 YAML 是 Agent 展开契约，不能直接作为 CLI values；创建实例后必须把当前 run 的 Global master IP 显式写入 `installerHost.ip`、`global.vip.address`、`global.console.clusterHA/platformDomain`，把 Workload master IP 写入 `apiServer.endpoint`、`apiServer.keepalived.vip` 和 control-plane 节点列表，并把两个 worker IP 写入 worker 节点列表。不能把普通节点 IP 宣称为多 master 高可用 VIP。

默认执行阶段为：凭据预检查 → 镜像解析 → 创建 Global 云主机 → 创建 Workload 云主机 → 部署 Global 核心 → 创建 Workload → 汇总状态。跳过 NFS 和普通可选 Cluster Plugin/Operator；版本 profile 的扩展列表只作兼容性目录，不自动补装。用户明确提出某项能力后，才按 capability-dependency-workflow 解析、下载、上传和验证依赖。该场景是完整的 Global + Workload 测试环境，不复用 `instance-manager create-acp-set` 的旧通用主机规格。

### Global 高可用场景流程

`global-ha-haproxy` 超出个人配额，仅供参考；`global-ha-environment`（自建 VIP/HAVIP）和 `deploy-acp-with-plugins` 仅作为已有精准 key 的兼容场景保留，不在默认场景菜单和推荐输入中展示。使用隐藏的 `global-ha-environment` 精准 key 时读取：

```text
scenarios/global-ha-environment.yaml
profiles/acp/<major>.<minor>.yaml
instance-manager/image-catalog.json
```

双自建 VIP 高可用场景默认 OS 按 ACP 版本兼容策略选择，允许 `osImage` 覆盖但必须满足兼容规则；固定创建三台 Global control-plane 和三台 Workload control-plane，全部使用 8C16G、50G 系统盘加 20G SATA 数据盘，不创建 worker。`globalVip` 和 `workloadVip` 都是运行时必填项，必须互不相同且不能与节点 IP 冲突；Global 使用 keepalived VRID `137`，Workload 使用 VRID `136`。

专用场景阶段为：凭据预检查 → 镜像解析 → 创建 Global 和 Workload 云主机 → 合并发送机器通知 → 部署 Global（含 installer/core 下载、安装/登录 `ac`）→ 创建 Workload → 汇总验证。不得准备 NFS，不安装普通可选插件。installer/core 下载从 ACP profile 获取完整 `platformVersion`，默认在 Global 节点请求 ctyun `acp/v<major>.<minor>/` 目录，并精确匹配 `installer-core-v<完整版本>-x86.tar`；对象下载使用 `?download=1`，服务端 302 的签名地址不写入日志或 state。显式下载地址只作为 URL 覆盖。

## 1. 生成或更新总 values

根据用户自然语言需求创建：

```text
global-orchestrator/values/values-<runId>.yaml
```

`runId` 每次执行都新生成，格式为 `<slug>-<YYYYMMDD-HHMMSS>-<4hex>`，例如 `global-20260627-143012-a3f9`。同一次组合流程中的 Global、Workload、Extensions values 和内部 output/state/generated/token/env 路径应使用同一个 runId 或带相同 runId 前缀；但新建 ACP 的首个 Kubernetes / Global 集群名称固定为 `global`，不要向用户询问 `cluster.name`。

参数完整时直接生成该 values 文件，不要询问“是否替换参数”或“是否覆盖 values”。本地 Python 片段如果只是用于解析用户输入、校验 YAML、生成 values，也属于已授权准备动作，直接执行。

从 `global-orchestrator/values/global-orchestrator-values.template.yaml` 复制生成真实运行 values，`global-orchestrator-values.example.yaml` 只作具体示例。复制后必须替换：

- `cluster.name` 固定写 `global`；
- `paths.*`；
- `installerHost.*`；
- `global.console.*`；
- `global.nodes.controlPlanes` / `global.nodes.workers`；
- `global.admin.password` 和 registry 凭据；
- `expected.minCPU` / `expected.minRAMMiB`。

## 2. 创建或确认云主机

如果用户要求自动创建机器，先检查凭据：

```bash
test -n "${CTYUN_RELAY_AK:-}" && test -n "${CTYUN_RELAY_SK:-}" && echo "ctyun relay credentials loaded"
```

如果缺失，先提示用户向环境管理员申请并在启动 Claude Code 前 export，或使用本机私有 settings 注入；不要继续执行 create。

凭据存在、参数完整且用户已经表达创建/部署 ACP 意图后，先自动检查 `ssh.publicKeyFile` 存在，再直接调用创建命令，不再二次确认费用或规格：

```bash
test -s ~/.ssh/id_rsa.pub
python3 instance-manager/ctyun_instance_manager.py create \
  --name-prefix <name-prefix> \
  --flavor-name <flavor> \
  --count <count> \
  --boot-disk-size <gb> \
  --image-id <image-id> \
  --image-type <0-private-or-1-public> \
  --ssh-public-key ~/.ssh/id_rsa.pub \
  --batch-label \
  --result-file instance-manager/create-result-global.json \
  --yes
```

创建后读取 `instance-manager/instances-state.json`，把新节点 IP 写回总 values。配置企业微信机器人时，instance-manager 会发送机器名、IP、状态、规格和镜像摘要。不要把已 release 或非 running 的 IP 写进部署 values。规格默认优先尝试当前有资源的 `s2` 系列：2C4G=`s2.large.2`、4C8G=`s2.xlarge.2`、8C16G=`s2.2xlarge.2`、16C32G=`s2.4xlarge.2`；用户给镜像名时优先传 `--image-name`，由 `instance-manager/image-catalog.json` 按 `imageName` / `aliases` 解析成 imageID/imageType；catalog 未命中且未明确私有镜像时，按公共镜像 `--image-id <镜像名称> --image-type 1` 处理；明确私有镜像但 catalog 未命中时才要求 `--image-id <private-image-id> --image-type 0` 或维护 catalog 映射。

## 3. 执行全流程

参数完整、凭据可用、values 已生成后，先执行只读 `plan-only`，然后必须通过 Job Manager 启动后台 Worker；使用后台执行和会话持续跟踪：

```bash
python3 global-orchestrator/global_orchestrator.py \
  --values global-orchestrator/values/values-<runId>.yaml \
  --step plan-only

python3 deployment-job/deployment_job_manager.py start \
  --values global-orchestrator/values/values-<runId>.yaml \
  --run-id <runId> \
  --yes
```

`start` 返回后立即向用户报告配置摘要和 runId。按 SKILL.md 持续轮询 Job Manager 并反馈。企业微信用户也可主动查询。

```text
部署状态 <runId>
部署日志 <runId>
```

不要在以下阶段之间继续询问用户：

- `plan-only`：只读校验台账并生成下游 values；
- `download-installer`：先读取本地 `series/<major>.<minor>/contract.yaml` 和当前完整版本 AC 下载清单，再在 Agent / Global kind 机器读取 ctyun 内网目录，精确匹配 `installer-core-v<完整版本>-x86.tar`，使用对象链接的 `?download=1` 下载；若当前完整版本清单不存在，setup 前失败，不在线猜测或跨补丁复用。`violet-ac` 仅为系列契约允许时的兼容回退。Global 安装的 Kubernetes/CRI 镜像仓库另由 `profiles/acp/<major>.<minor>.yaml` 按完整 ACP 版本注入。
- `install-ac-cli` / `ac-login` / `generate-platform-token`：基础安装全部关闭；仅用户显式启用依赖 ACP CLI 的模式时执行。
- `init-nodes`：先在 Agent / Global kind 机器检查/补装下载、解压和镜像同步依赖命令（默认 `wget`、`tar` 和 `skopeo`），再解压安装包；所有 Global control-plane/worker 目标节点检查/补装全节点初始化依赖命令（默认 `iptables` 和 `tar`，即使旧 values 的 `targetRoles` 只写了部分角色也会覆盖 control-plane/worker），再复制 `init.sh`、修复 GRUB、写 DNS，默认自动扩容 `/` 所在分区（yum/dnf 安装 `cloud-utils-growpart`、apt 安装 `cloud-guest-utils`，执行 `growpart <disk> <partnum>`，再按 ext/xfs 执行 `resize2fs` 或 `xfs_growfs`；非普通分区如 LVM 会跳过），最后执行 `bash /tmp/init.sh --update-cmdline`，节点可能重启；
- `bootstrapPackages`：ACP 4.4 在 init 完成、setup 之前按 `acp-4.4-installation.md` 准备精确的 8 个必需包到 `plugins/`；不使用部署后补 Console 代替。
- `setup-installer`：8 项完整后才进入 Agent 的 installer 目录执行 `bash setup.sh`；
- `install-global`：先通过 kind installer API `http://<installerHost.ip>:8080` POST `/api/config` 创建 Global；版本/registry 端口是 `11443`，不要把 `installerHost.endpoint` 写成 `9443`；按 `global.version` 解析 installer registry 中的 k8s/cri latest tags，并等待 tags 稳定；随后按心跳轮询 `/api/progress`，只输出摘要，不刷实时长日志；`execution.platformInstallWaitTimeoutSeconds: 0` 表示不限制总等待时长，长期无变化只在 state 的 `waitProgress.analysis` 记录/提示，不重复 POST `/api/config`；


- `install-global-extensions`：仅在能力计划明确请求 Global 扩展时执行；profile 中的扩展目录只作兼容性参考，不自动触发下载或安装。按当前系列契约和完整版本清单精确匹配包名/架构/版本，在 Global 节点下载后传给 `violet push`；只有系列契约明确允许、精确包不可用且必须通过 Marketplace 解析时才要求 `AC_ACCOUNT/AC_USERNAME/AC_PASSWORD`。已存在项跳过，未知状态 fail closed。
- `verify`：同时检查 installer 顶层完成状态、全部节点 Ready、ClusterModule 健康、必需 ModuleInfo 准确版本 Running、AppRelease 与 Pod 健康、Console GET 2xx；检查失败不能降级为成功。安装器退出仅允许使用该 run/endpoint/values 匹配的持久化结果。用户要求登录与性能验收时继续实际浏览器测试。
- Global 通知可能包含默认登录凭据。发送前检查通知配置和内容，未授权或含明文密码时禁用外发。

Global 安装等待参数含义：`platformInstallTimeoutSeconds` 是单次 installer HTTP/API 请求超时；`platformInstallPollIntervalSeconds` 是 `/api/progress` 轮询间隔；`platformInstallProgressIntervalSeconds` 是心跳摘要输出间隔；`platformInstallWaitTimeoutSeconds` 是总等待超时且 `0` 表示不限制；`platformInstallStagnantWarningSeconds` 是进度无变化告警阈值，只告警并继续心跳。

启动 kind installer 的底层命令必须是：

```bash
cd /root/installer && bash setup.sh
```

不要改成 `bash /root/installer/setup.sh` 或 `bash installer/setup.sh`。

## 4. 验证收尾

`--step all --yes` 执行到 `install-global` 成功后，编排器会在本机输出 Console URL、用户名和 `platformAccessFile` 路径；admin 密码写入该文件。

## 5. 创建业务 / Workload / Region 集群

如果用户继续要求创建业务集群，按 `workload-cluster-workflow.md` 生成：

```text
workload-cluster/values/values-<workload-name>-<runId>.yaml
```

参数完整且用户已经表达创建业务集群意图后，直接执行：

```bash
python3 workload-cluster/workload_cluster.py \
  --values workload-cluster/values/values-<workload-name>-<runId>.yaml \
  --step all \
  --yes
```

生成 Workload values 时，Kubernetes/CRI 版本及仓库策略必须与 Global 一致；内置场景按 `workload.version.policy: same-as-global` 从 ACP profile 的 `kubernetes.global` 继承，不写死具体版本。不要在 values 生成、manifest 生成、server dry-run、apply、wait、verify 之间逐阶段询问。Global 已完成 `ac login` 时可设置 `global.backend: ac`，在 Global 节点复用 `apitest` session 执行 `ac apply/get`，不需要额外获取业务集群 kubeconfig。业务集群 Ready 后自动执行 `ac config sync`，确保新业务集群出现在 Global 节点 `~/.kube/config` 中。完整 manifest 包含 registry password 和 SSH privateKey，只写入 git 忽略的 `workload-cluster/output/`；终端只输出脱敏 manifest。

## 6. 安装集群插件 / Operator

如果用户要求安装集群插件或 Operator，按 `cluster-extensions-workflow.md` 生成：

```text
cluster-extensions/values/values-extensions-<runId>.yaml
```

参数完整且目标集群可访问后，直接执行：

```bash
python3 cluster-extensions/cluster_extensions.py \
  --values cluster-extensions/values/values-extensions-<runId>.yaml \
  --step all \
  --yes
```

Cluster Plugin 的 `ModuleInfo` 必须 apply 到 Global 集群，并通过 label 指定目标集群；Operator 的 `Subscription` 必须 apply 到实际目标集群。默认使用 kubeconfig；启用 `backend: ac` 时先在 Global 节点执行 `ac config sync`，再复用 `apitest` session 切换目标集群执行 `ac apply/get`。扩展包 push 和资源 apply 固定串行执行，全部 apply 完后再统一 wait/verify，避免并发和 `ac config use-cluster` 上下文竞态；NFS `storagePreflight/nfs` 默认只输出非阻塞告警，只有显式 `storage.nfs.preflight.blockReady=true` 才阻塞插件 Ready。不要在 values 生成、扩展包 push、manifest 生成、server dry-run、apply、wait、verify 之间逐阶段询问。完整 manifest 和 state 只写入 git 忽略的 `cluster-extensions/output/`、`cluster-extensions/state/`；终端只输出脱敏信息。

## 7. 运行平台 API 自动化测试

如果用户要求部署后做平台自动化验收，按 `acp-test/README.md` 生成：

```text
acp-test/values/values-<run-name>-<runId>.yaml
```

参数完整、平台/registry/节点访问凭据已通过环境变量或 `platform.tokenFile` 提供后，直接执行：

```bash
python3 acp-test/acp_test.py \
  --values acp-test/values/values-<run-name>-<runId>.yaml \
  --step all \
  --yes
```

不要在 values 生成、镜像同步、env 渲染、Docker 容器启动、wait、verify、report 之间逐阶段询问。后续状态查询固定使用：

```bash
python3 acp-test/acp_test.py --values acp-test/values/values-<run-name>-<runId>.yaml --step status
python3 acp-test/acp_test.py --values acp-test/values/values-<run-name>-<runId>.yaml --step logs --tail 200
python3 acp-test/acp_test.py --values acp-test/values/values-<run-name>-<runId>.yaml --step verify
python3 acp-test/acp_test.py --values acp-test/values/values-<run-name>-<runId>.yaml --step report
```

镜像同步默认通过 SSH 在 Global master 上执行 `skopeo`，带 `--override-os=linux --override-arch=amd64`，从无需认证的 `mirror.invalid` 拉取必选 Ares 镜像和按测试范围启用的场景测试镜像，再带目标 registry 凭据推送到当前平台 `11443` registry 的 `automation` 项目；目标 registry 凭据默认在 Global 节点执行 `ac config use-cluster global && ac -n cpaas-system get secret registry-admin -o json` 读取当前 Global 的 Secret，不依赖 kubectl 当前上下文。Ares `TOKEN` 优先来自 `platform.tokenEnv`，再从 Global 编排器生成的 `platform.tokenFile` 读取，最后才使用 `platform.tokenGenerate`。`required: false` 的场景镜像同步失败不阻断整体流程；只有源仓库 x509 证书错误时才在 values 中显式设置 `registry.source.tlsVerify=false` 追加 `--src-tls-verify=false`。`report` 阶段只从 `allure-report/` 重新生成 `<container-name>-allure-report.tgz` 并拉回本地 `output.reportArchiveFile`（默认 `acp-test/output/<runName>-allure-report.tgz`），不会复用已有 `report.tar`；Allure Web 服务默认关闭，显式启用时只能绑定回环地址并通过 SSH tunnel 访问；Ares 容器非 0 退出或 Allure 有 failed/broken 时，只要报告已完整生成，就直接导出报告，不自动重跑。`all`/`all-with-retry` 不自动发送企业微信通知；只有用户显式执行 `acp_test.py --step notify --yes` 时才发送当前测试摘要、本地报告路径和可用的 Allure Web 地址。完整 env、state、result 和 report 包只写入 git 忽略的 `acp-test/output/`、`acp-test/state/`。

## 8. 清理历史运行产物

清理本地历史 output/state/values/generated/result/access/token/env 文件时，先 dry-run：

```bash
python3 acp-cleanup/cleanup_runtime.py --scope all
```

确认删除时追加 `--yes`，也可保留最近一次：

```bash
python3 acp-cleanup/cleanup_runtime.py --scope all --older-than-days 7 --keep-latest 1 --yes
```

该工具只清理本地 allowlist runtime 文件，不释放云主机、不删除远端容器，也不会删除 `*.template.yaml`、`*.example.yaml`、profile、catalog、reference 或源码文件。
