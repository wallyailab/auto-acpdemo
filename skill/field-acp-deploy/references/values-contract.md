# Values Contract

本文件定义从自然语言需求生成 ACP 自动部署 values 的规则。

## 先形成部署 spec

从用户输入中抽取并记录：

| 类别 | 字段 | 说明 |
|---|---|---|
| 集群 | `cluster.name`、`cluster.type` | 新建 ACP 的第一个 Kubernetes / Global 集群名称固定为 `global`；不要向用户询问 Global 名称，只有 Workload 集群名称需要输入 |
| 拓扑 | control-plane 数量、worker 数量 | 例如 `1 master 1 node` 映射为 1 个 control-plane、1 个 worker |
| 规格 | CPU、内存、系统盘、数据盘、flavorName | 用于 instance-manager 创建参数和 expected 校验；当前优先使用有资源的 `s2` 系列：2C4G=`s2.large.2`、4C8G=`s2.xlarge.2`、8C16G=`s2.2xlarge.2`、16C32G=`s2.4xlarge.2` |
| 操作系统 | image / OS、imageID、imageType | 用户给镜像名称或 ID 均可；先查 `instance-manager/image-catalog.json` 的 `imageName` / `aliases`，命中则使用 catalog 中的 `imageID` / `imageType`；未命中且未明确私有镜像时按公共镜像处理（`imageID=imageName`，`imageType=1`）；明确私有镜像但 catalog 未命中时才要求提供 imageID 或维护映射，例如 `openEuler-24.03-LTS-SP1` 私有镜像 ID `34f04c7c-5881-46d4-8028-86aa09fda1b4` |
| installer | `downloadMode`、`downloadUrl`、`packagePath`、`extractDir`、`ctyunRepository.*`、`violetAc.*` | 下载包后解压出 `installer/res/init.sh`；默认在 Global 节点进入 ctyun `acp/v<major>.<minor>/` 目录，精确获取 `installer-core-v<完整版本>-x86.tar`；`downloadUrl` 只作为显式 URL 覆盖，`violetAc.*` 保留给兼容模式 |
| Agent | installerHost IP | 单 master Global 场景下通常同时是 control-plane、kind Agent、installer host |
| 平台账号 | `global.admin.*` | 使用部署模板或本次指定的本地配置，不回显密码 |
| ACP CLI | `acCli.*` | 默认在 Global 节点安装 `/usr/bin/ac`，ACP CLI 不作为基础部署阶段；只有用户显式要求 CLI/API 测试时才启用 |
| 网络 | console domain / VIP / CIDR | Global installer config 必须始终包含 VIP 地址；单 master 缺失时默认用 master IP，多 master 必须显式提供 `global.vip.address` 或明确的 `global.console.clusterHA`；CIDR 缺失时先按实验环境最小值生成，真实交付必须确认 |
| SSH | username、port、keyFile、publicKeyFile | 默认 root/22/`~/.ssh/id_rsa` 与 `~/.ssh/id_rsa.pub`；不要要求用户提供私钥内容 |
| 业务集群 | workload/region cluster name、VIP、CIDR、节点、版本 | 业务集群名称由用户输入，不能使用 `global`；创建业务集群时生成 `workload-cluster/values/values-<name>.yaml` |

信息缺失时，优先保留模板已有默认值；不要为了“提醒填写”把默认值改成 `<placeholder>`。只有没有安全默认值、且影响费用、安全、网络拓扑或安装结果的不确定项才问用户确认。但 Global 集群名称不是可询问项：新建 ACP 的首个 Kubernetes / Global 集群名称固定写 `global`。

## 场景路由与 Profile 顺序

- 先读场景目录。未指定场景时默认使用 `quick-create-democluster`。显式指定的场景优先，未知或冲突的场景需澄清。缺少完整版本时询问版本。
- 个人配额为 48 核、96 GiB 内存、600 GiB 磁盘。默认 Global 包含 1 台 12C24G Master 和 4 台 8C16G Worker。每台系统盘 50 GiB。ACP 4.5 以下每台数据盘 70 GiB，Installer 使用 Master。4.5 起增加 1 台 4C8G 独立 Registry 作为 Installer 主机，全部 6 台的数据盘均为 50 GiB。两种方案都用满磁盘配额，创建前核对账号剩余量。
- 场景选择后先应用 scenario 默认值，再把该场景缺少的全部 requiredInputs 汇总成一次询问。补齐前不解析 profile。
- 场景参数完整后先按 `scenarios/os-compatibility.yaml` 校验 ACP 节点 OS：ACP 4.4 支持 Kylin V11、Ubuntu 22.04 LTS（内核 5.15.0-56-generic）；ACP 4.5+ 按对应文档校验 OS，Kylin V10、Ubuntu 24.04 以下及其它 OS 都直接拒绝；通过后才读取 profile 和检查凭据。
- Profile 不能单独触发部署，也不能参与场景推断。OS 校验通过后，才按 `acpVersion` 提取 `acpSeries` 并读取 profile。
- `quick-create-global` 与 `quick-create-acp` 只能由各自精确 key 选择，不再根据“快速创建”、版本号、`Global-only` 等关键词自动判断，两个场景不得合并。

`quick-create-acp` 场景的默认 OS 按 ACP 版本策略选择：4.4 以下使用 Kylin V10 SP3，4.4 及以上使用 Kylin V11；Global 为 1 个 16C32G/50G control-plane，Workload 为 1 个 8C16G/50G+50G 数据盘 control-plane 和 3 个 8C16G/50G+50G 数据盘 worker。Global 和 Workload 均为单 master，不提供高可用能力；Global 和 Workload 入口分别使用对应 master IP，Workload keepalived 关闭。默认只执行 Global + Workload 创建和基础健康检查，NFS 和普通可选 extensions 关闭；版本 profile 只声明兼容包和版本契约；普通可选扩展只有用户明确选择时才安装；ACP 4.4 文档要求的 8 个必需匹配包由 `installer.bootstrap` 契约在 setup 前准备，不属于普通可选扩展。

Global-only 快速场景使用 `tools/acp-deploy-cli/scenarios/quick-create-global.yaml`：默认 OS 必须按 `os-compatibility.yaml` 选择（ACP 4.4 以下为 Kylin V10 SP3，ACP 4.4 及以上为 Kylin V11），再从 image catalog 解析对应 x86_64 公共镜像；使用 1 个 16C32G/50G control-plane，workers 为空，并跳过 Workload、NFS 和普通可选 extensions；扩展由能力计划按需选择、下载和安装。运行 values 可从 `global-orchestrator/values/quick-global-values.template.yaml` 生成，但必须用用户输入的完整 ACP 版本及其系列 profile 覆盖模板示例版本；scenario 不提供默认 ACP 版本。

`scenarios/*.yaml` 是 Agent 展开契约，不是底层 CLI 可直接使用的 values。快速场景创建实例后，必须从当前 run 的实例创建结果解析实际 IP，并显式写入下游 values：Global master IP 写入 `installerHost.ip`、`global.vip.address`、`global.console.clusterHA` 和 `global.console.platformDomain`；Workload master IP 写入 `apiServer.endpoint` 与 `apiServer.keepalived.vip`，同时写入 `nodes.controlPlanes[].ip`，两个 worker IP 写入 `nodes.workers[].ip`。不得把 scenario 中的 `fromInstanceGroup` 或 `runtimeValues.*FromInstanceGroup` 原样复制给 CLI。

专用场景文件：

```text
tools/acp-deploy-cli/scenarios/global-ha-environment.yaml
tools/acp-deploy-cli/profiles/acp/<acpSeries>.yaml
tools/acp-deploy-cli/instance-manager/image-catalog.json
```

双自建 VIP 高可用场景默认 OS 按 ACP 版本策略选择，可由 `osImage` 覆盖但必须满足兼容规则；固定 Global 三 control-plane 和 Workload 三 control-plane，全部使用 8C16G、50G 系统盘加 20G SATA 数据盘，均不创建 worker。`globalVip` 和 `workloadVip` 必须运行时同时提供、互不相同且不能与节点 IP 冲突；Global 使用 keepalived 自建 VIP 和 VRID `137`，Workload 使用自建 VIP 和 VRID `136`。Workload Kubernetes/CRI 版本从 Global profile 继承；NFS 和普通 extensions 保持关闭。

天翼云单 HAProxy 场景超出个人配额，仅供参考，实现使用 `tools/acp-deploy-cli/scenarios/global-ha-haproxy.yaml`；自建 VIP/HAVIP 的 `global-ha-environment` 仅保留精准 key 兼容入口。

通用场景文件：

```text
tools/acp-deploy-cli/scenarios/deploy-acp-with-plugins.yaml
tools/acp-deploy-cli/profiles/acp/<acpSeries>.yaml
```

`acpVersion` 与 `acpSeries` 必须分开处理：去掉完整版本可选的前导 `v`，取数字版本前两段作为 `acpSeries`。例如 `4.0.1`、`v4.0.12` 都使用 `profiles/acp/4.0.yaml`，但 installer 包名、`platformVersion` 和下游 values 仍使用各自完整版本。读取系列 profile 后必须展开所有 `<acpVersion>` / `v<acpVersion>` 占位符；系列文件不存在时失败，不允许回退到其它系列。ACP 4.0、4.1、4.2 profile 必须向 Global installer config 顶层显式写入 `product: [base, acp]`，只安装基础平台和容器平台，不能依赖 installer 默认产品列表，否则会额外请求 `asm-global` 和 `application-services-core`。所有 ACP profile 都必须写入 `elasticSearch.runOnMaster=false` 和 `elasticSearch.isUseDefault=false`，使 kind installer 默认不安装内置 Elasticsearch；绝不能把该关闭配置写入 `global.extraPlugins.elasticSearch` 或下游 `extraPlugins.elasticSearch`，因为 installer 会按字段存在尝试安装名为 `elasticSearch` 的额外 ModulePlugin。日志和其它产品插件仍由后续受控扩展流程按场景安装。

隐藏的常用插件环境兼容场景只从用户输入抽取并确认两类必填变化项：`osImage`、`acpVersion`；`osImage` 应能通过 image catalog 解析，并必须满足 `os-compatibility.yaml`；`installerDownload` 仅作为可选覆盖。固定默认项来自 scenario：Global 1 master（16C32G、100G，允许调度）、Workload 1 master + 3 worker（均 8C16G、50G，worker 各 1 块 20G 数据盘）、必装 monitoring/logging/NFS 和默认安装/登录 ACP CLI `ac`。ACP 版本差异来自 profile：installer/core 包下载方式、ACP CLI 默认值、Kubernetes/CRI 版本和仓库（ACP 4.0 使用 legacy `ait/*` 仓库）以及插件配置。用户输入 `ACP 4.3.1` 或 `ACP v4.3.12` 时，先去掉可选前导 `v` 并保留完整 `acpVersion`，再取前两段为 `acpSeries=4.3`，两者都读取 `4.3.yaml`。读取后将 profile 中的 `<acpVersion>` / `v<acpVersion>` 展开为完整版本；ctyun repository 因而分别进入同一个 `acp/v4.3/` 系列目录并精确匹配 `installer-core-v4.3.1-x86.tar` / `installer-core-v4.3.12-x86.tar`。不得把系列号 `4.3` 当作安装版本，也不得跨系列回退；installer 下载架构默认 `x86`，即使机器架构是 `amd64`。

只有 OS 镜像无法解析、ACP 版本格式无效、对应 `major.minor` 系列 profile 不存在、`downloadMode=url` 但 installer 下载地址缺失、ctyun 仓库无法找到唯一完整版本 x86 包、凭据缺失或资源释放/删除时才中断询问。

## 默认值规则

生成总 values 时，以下字段未被用户显式覆盖就保留默认值：

```yaml
global:
  admin:
    username: admin
    password: "<由本地配置提供>"
  version:
    kubernetes: latest
    cri: latest
    latestMinWaitSeconds: 30
    latestMaxWaitSeconds: 120
    latestPollIntervalSeconds: 5
    latestStableSeconds: 10
  network:
    cniType: ovn
    dualStack: false
    ipv4:
      clusterCIDR: 10.3.0.0/16
      serviceCIDR: 10.4.0.0/16
      joinCIDR: 100.64.0.0/16

acCli:
  enabled: false
  install:
    enabled: false
    url: https://downloads.invalid/attachments/knowledge/acp_cli/ac-linux-amd64
    path: /usr/bin/ac
  login:
    enabled: true
    session: apitest
    username: admin
    password: "<由本地配置提供>"
  token:
    enabled: true
    kubeconfig: /root/.kube/config
    expirationYears: 10
    outputEnvName: ACP_PLATFORM_TOKEN
    outputFile: global-orchestrator/state/<runId>-platform-token.env

ssh:
  username: root
  port: 22
  keyFile: ~/.ssh/id_rsa
  publicKeyFile: ~/.ssh/id_rsa.pub
  password: ""

nodeInit:
  init:
    nameserver: 223.5.5.5
    lockResolvConf: true
    agentRequiredCommands:
      - wget
      - tar
      - skopeo
    requiredCommands:
      - iptables
      - tar
    growRootPartition: true
    updateCmdline: true
```

如果用户没有提供平台 admin 密码，不要追问，使用默认值。部署完成后，编排器会把 Console URL、用户名和密码写入 `paths.platformAccessFile` 指定的本地文件，终端只输出文件路径。

## SSH key 规则

- 默认使用 `~/.ssh/id_rsa` 和 `~/.ssh/id_rsa.pub`。
- 不自动生成 SSH key pair；如果默认文件不存在，前置阶段提示用户先执行 `ssh-keygen` 或显式指定已有 key。
- 创建云主机时必须把 `ssh.publicKeyFile` 传给 `instance-manager --ssh-public-key`，保证注入云主机的公钥和后续部署使用的私钥来自同一组配置。
- `plan-only` 会校验 `ssh.keyFile` / `ssh.publicKeyFile` 是否存在，并在可行时校验公私钥是否匹配。
- 如果用户使用 SSH agent，可以清空 `ssh.keyFile`，但创建新云主机前仍需要显式提供 `ssh.publicKeyFile`。

## 总 values 是唯一人工维护入口

每次执行前先生成唯一 runId，格式为：

```text
<slug>-<YYYYMMDD-HHMMSS>-<4hex>
```

优先维护本次执行专用 values：

```text
global-orchestrator/values/values-<runId>.yaml
```

同一次组合流程中的 Global、Workload、Extensions、API Test values 和内部 output/state/generated/token/env/report 路径应使用同一个 runId 或带相同 runId 前缀；但 values 内的 `cluster.name` 仍固定为 `global`。不要生成或复用固定 values 文件名。

每个工具的 `*-values.template.yaml` 是 AI 生成运行 values 的复制源，`*-values.example.yaml` 只作为具体示例；真实执行文件必须另存为唯一 `values-*.yaml`。

不要直接维护这些生成物：

```text
node-initializer/values/generated-*.yaml
platform-installer/values/generated-*.yaml
global-orchestrator/state/*-state.json
```

## 路径规则

从 `tools/acp-deploy-cli/` 工作目录运行工具时，values 中建议使用相对路径：

```yaml
paths:
  instanceStateFile: instance-manager/instances-state.json
  generatedNodeInitValues: node-initializer/values/generated-<runId>.yaml
  generatedPlatformInstallValues: platform-installer/values/generated-<runId>.yaml
  orchestratorStateFile: global-orchestrator/state/<runId>-state.json
  platformAccessFile: global-orchestrator/state/<runId>-access.txt
```

如果用户显式指定工作区，也可以改成绝对路径。不要提交作者本机的临时绝对路径。

## Global VIP 规则

installer config 无论是否启用自建 VIP，都必须写入 VIP 地址。生成 values 时优先使用 `global.vip.address`，为空时再使用 `global.vip.ip`；单 master 且未显式配置时默认使用该 master IP；多 master 必须显式配置 `global.vip.address`，或明确把 `global.console.clusterHA` 作为 VIP 地址，否则在校验阶段报错。`global.console.clusterHA` 为空时默认使用最终 VIP 地址，不能包含端口。`global-ha-environment` 的 Global 和 Workload 都启用自建 VIP，两个地址必须不同且不能是节点 IP；Global VRID 使用 `137`，Workload VRID 使用 `136`。

## 单 master Global 规则

当 Global 只有一个 master：

- 该节点同时是 control-plane、kind Agent、installer host；
- `global.vip.address` 可以留空，生成 installer config 时默认使用该 master IP；
- 常用插件环境场景必须设置 `global.nodes.controlPlanesAppDeployable: true`，让 Global 单 master 可调度；
- 该节点可以也是 node init 目标；
- 初始化顺序必须把 Agent/master 排在最后，避免它先重启导致无法继续复制 `init.sh`；
- Agent 恢复 SSH 后，再进入 installer 目录执行 `bash setup.sh`。

## installer 规则

默认不要求用户提供安装包下载链接。`installerHost.endpoint` 是 kind installer API，固定使用 `http://<installerHost.ip>:8080`；`11443` 只用于版本/registry，不能把 endpoint 写成 `9443`。按 ACP version profile 生成：

```yaml
installerHost:
  ip: 10.0.0.10
  endpoint: http://10.0.0.10:8080
  downloadMode: ctyun-repository
  downloadUrl: ""
  ctyunRepository:
    listingUrl: https://packages.invalid/?bucket=example-bucket&prefix=acp%2f
    platformVersion: v4.3.1
    arch: x86
  packagePath: /root/installer-core-v4.3.1-x86.tar
  extractDir: /root
  initScriptRelativePath: installer/res/init.sh
  initScriptPath: /root/installer/res/init.sh
  setupDir: /root/installer
  setupScript: setup.sh
  violetAc:
    ac:
      url: https://catalog.invalid
      accountEnv: AC_ACCOUNT
      usernameEnv: AC_USERNAME
      passwordEnv: AC_PASSWORD
      arch: x86
      platformVersion: v4.3.1
      downloadDirectory: /root
      downloadCommand: download-pkg
```

`download-installer` 阶段默认在 Global / Agent 机器上读取 ctyun `acp/v4.3/` 大版本目录 HTML，精确匹配 `installer-core-v4.3.1-x86.tar`，再通过对象链接追加 `?download=1` 下载并保存到 `installerHost.packagePath`。如果用户显式提供下载 URL 或 `wget "https://..." -O xxx` / `curl ...` 命令，则写入 `downloadUrl` 作为覆盖，编排器继续使用原 URL 下载逻辑；显式设置 `downloadMode=violet-ac` 时保留旧的 violet 下载逻辑。只有显式设置 `downloadMode=url` 且没有 URL 时才提示补齐；包已预置时使用 `downloadMode=skip`。不要把 `init.sh` 理解成下载前就存在的文件；它来自安装包解压后的 `installer/res/init.sh`。

## ACP CLI 规则

基础安装 `acCli.enabled=false`，不安装 `ac`、不登录、不生成长期 token；只有用户明确选择依赖 ACP CLI 的模式时才启用。ACP 4.4 的 8 个 Required Aligned Extensions 由 `installer.bootstrap` 在 setup 前准备，详见 `acp-4.4-installation.md`。

`generate-platform-token` 会通过 SSH 静默读取远端 `/root/.kube/config` 中的登录 token，只用于调用 `<platform.url>/auth/v1/accesstoken` 创建长期 token。长期 token 只能写入 git 忽略的 0600 env 文件，例如：

```text
global-orchestrator/state/<runId>-platform-token.env
```

state/result/终端只记录 token 文件路径和过期时间，不记录 kubeconfig 内容、短期 token 或长期 token 明文。

## 业务集群 values 规则

创建业务 / Workload / Region 集群时，优先维护：

```text
workload-cluster/values/values-<workload-name>-<runId>.yaml
```

生成模板和示例分开维护：

```text
workload-cluster/values/workload-cluster-values.template.yaml
workload-cluster/values/workload-cluster-values.example.yaml
```

业务集群首版固定支持 kube-ovn overlay、IPv4、keepalived VIP 和同一 SSH key 登录节点。`apiServer.keepalived.vrid` 默认使用 `136`，不要默认和 Global 的 `137` 相同；多个业务集群都使用自建 VIP 时要分配不同 VRID。参数完整时直接生成本次执行专用 values，并执行：

```bash
python3 workload-cluster/workload_cluster.py \
  --values workload-cluster/values/values-<workload-name>-<runId>.yaml \
  --step all \
  --yes
```

业务集群 registry 凭据默认从当前 Global 的 `cpaas-system/registry-admin` Secret 实时读取；多套 ACP 不共用 registry 密码。默认 `global.backend: kubectl`；Global 已完成 `ac login` 时可设置 `global.backend: ac`，在 Global 节点执行 `ac config use-session apitest && ac config use-cluster global && ac apply/get`。业务集群 Ready 后会执行 `ac config sync`，把新业务集群写入 Global 节点 `~/.kube/config`，供后续 `use-cluster <workload>` 使用。完整 manifest 包含 registry password 和 SSH privateKey，只写入 `workload-cluster/output/`，终端输出脱敏 manifest。

## 集群扩展安装 values 规则

安装 Cluster Plugin / Operator 时，优先维护：

```text
cluster-extensions/values/values-extensions-<runId>.yaml
```

公共 values 模板和示例分开维护：

```text
cluster-extensions/values/cluster-extensions-values.template.yaml
cluster-extensions/values/cluster-extensions-values.example.yaml
```

扩展组件目录：

```text
cluster-extensions/catalog/extensions.yaml
```

插件 / Operator 参数片段按类型放置：

```text
cluster-extensions/templates/cluster-plugins/<plugin-name>.yaml
cluster-extensions/templates/operators/<operator-name>.yaml
```

后续安装扩展时，先查 catalog：如果用户说的是功能能力（如 log），按 `features[].plans[]` 找到需要的组件和依赖；如果用户说的是具体组件，按 `components[].key/moduleName/packageName` 找到类型和模板路径。再把模板片段复制到 `extensions.plugins[]` 或 `extensions.operators[]`。模板只固定扩展类型、字段结构、`appID` 和可复用默认配置；`version`、`package.appVersion`、`packagePath`、`startingCSV` 等随 ACP 版本或下载结果变化的字段不能写死，必须来自 `violet ac packages/download-app` 查询/下载结果或用户显式覆盖。

关键结构：

| 类别 | 字段 | 说明 |
|---|---|---|
| Global 访问 | `global.*` | Cluster Plugin 的 `ModuleInfo` 必须 apply 到 Global；也用于 Global 上的验证；支持 `backend: kubectl` 或 `backend: ac` |
| 目标集群访问 | `targetClusters[]` | Operator 的 `Subscription` apply 到实际目标集群；默认 kubeconfig，启用 `backend: ac` 时复用 Global 节点 `ac` session 切换目标集群 |
| 平台认证 | `platform.url`、`platform.tokenEnv`、`platform.usernameEnv`、`platform.passwordEnv` | `violet push` 使用；values 只保存 env var 名，不写明文 |
| Registry | `registry.address`、`registry.usernameEnv`、`registry.passwordEnv` | `violet push` 使用；values 只保存 env var 名 |
| violet | `violet.runMode`、`violet.binary`、`violet.install.*`、`violet.workingDirectory` | 默认 `global-ssh`，在 Global 节点安装并执行 `/usr/bin/violet`；`packagePath` 默认指向 Global 节点文件 |
| violet AC 下载 | `violet.ac.*` | 优先使用 capability plan 或 当前完整 ACP 版本清单解析出的精确 `packagePath`；仅当精确包不可用且系列契约允许 Marketplace 回退时才在 Global 节点执行 `violet ac login/packages/download-app`，并读取 `AC_ACCOUNT` / `AC_USERNAME` / `AC_PASSWORD`。 |
| 插件 | `extensions.plugins[]`、`extensions.plugins[].package` | 生成 `ModuleInfo`；`targetCluster` 写入 label，不决定 apply kubeconfig；`package` 固定 `appID` 或 `scenario`，`appVersion` 默认由 `violet ac packages` 解析 |
| Operator | `extensions.operators[]`、`extensions.operators[].package` | 默认生成 `Namespace` + `Subscription`；`targetCluster` 决定 apply kubeconfig 和 `violet --clusters`；`package` 固定 Operator `appID`，版本由 `violet ac packages/download-app` 解析或显式覆盖；`clickhouse-operator` 这类 upload-prerequisite 必须设置 `apply.enabled=false`，只上传包不创建 Subscription |

Cluster Plugin 安装：`ModuleInfo` 统一 apply 到 Global，目标集群通过 `metadata.labels.cpaas.io/cluster-name` 指定。Operator 安装：`Subscription` apply 到 `operators[].targetCluster` 对应 kubeconfig 或 `ac` 目标集群。启用 `backend: ac` 时先执行 `ac config sync` 再 `use-cluster`；扩展包 push 和资源 apply 固定串行执行，`all` 流程先用 `violet ac packages/download-app` 解析版本并推送，再逐个 apply，全部 apply 完后再统一 wait/verify，避免并发和 `ac config use-cluster` 全局上下文竞态。参数完整时直接生成本次执行专用 values，必要时先在 Global 节点下载并安装 `violet`，再按 `violet ac login → violet ac packages → violet ac download-app → violet push → dry-run/apply/wait/verify` 执行：

```bash
python3 cluster-extensions/cluster_extensions.py \
  --values cluster-extensions/values/values-extensions-<runId>.yaml \
  --step all \
  --yes
```

完整 manifest、state 和命令输出不得暴露 AC token、平台 token、平台密码、registry 密码或 kubeconfig 内容；完整 manifest 只写入 `cluster-extensions/output/`，state 只写入 `cluster-extensions/state/`。

## 平台 API 自动化测试 values 规则

运行 Ares API 自动化测试时，优先维护：

```text
acp-test/values/values-<run-name>-<runId>.yaml
```

公共 values 模板和示例分开维护：

```text
acp-test/values/acp-test-values.template.yaml
acp-test/values/acp-test-values.example.yaml
```

独立运行 API 自动化测试时，不要依赖 `acp_test.py` 的内置默认镜像；先从 `profiles/acp/<acpSeries>.yaml` 读取 `apiAutomation`，再生成真实 acp-test values。内置部署场景不自动执行该流程。

关键结构：

| 类别 | 字段 | 说明 |
|---|---|---|
| 平台访问 | `platform.url`、`platform.usernameEnv`、`platform.passwordEnv`、`platform.tokenEnv`、`platform.tokenFile`、`platform.tokenGenerate.*` | Ares 测试登录平台；`USERNAME`、`PASSWORD`、`TOKEN` 都写入 env，其中 TOKEN 必填；TOKEN 优先从 env 读取，再读 Global 编排器生成的 token env 文件，最后才现场生成；values 只保存 env var 名或文件路径，不保存明文 token |
| 测试范围 | `test.regionName`、`test.caseType`、`test.testcases`、`test.pyIgnore*` | 对应自动化指南中的 `REGION_NAME`、`CASE_TYPE`、`TESTCASES`、pytest 过滤参数 |
| 节点访问 | `nodeAccess.vmIps`、`nodeAccess.username`、`nodeAccess.passwordEnv`、`nodeAccess.keyFile` | Ares 访问业务集群节点；密码从 env 读取，key 只挂载路径 |
| Registry | `registry.destination.*`、`registry.source.*` | API 测试镜像默认从无需认证的 `mirror.invalid` 拉取，并通过 Global master 的 `skopeo` 直接推送到当前平台 `11443` registry；目标 Global registry 默认需要认证，优先启用 `registry.destination.fromGlobalSecret`，并用 `backend: ac` 在 Global 节点切回 `global` 后读取 `registry-admin` Secret；只有目标 registry 明确无需认证时才设置 `noAuth: true`；源仓库 x509 时才显式配置 `registry.source.tlsVerify=false` |
| 镜像 | `images.architecture`、`images.items[]` | 默认 `linux/amd64`，必选同步 Ares 镜像；`qaimages:helloworld`、Service Mesh、Data Services 等测试镜像按测试范围启用，`required: false` 时同步失败不阻断整体流程 |
| Runner | `runner.docker`、`runner.image`、`runner.reportRoot`、`run.waitTimeoutSeconds`、`run.pollIntervalSeconds` | 控制 Docker 启动 Ares 容器、报告目录和等待轮询；`waitTimeoutSeconds: 0` 表示不限制总等待时间，按 `pollIntervalSeconds` 探测到容器结束后进入 verify/report；报告完整时非 0 退出码和 Allure failed/broken 只作为报告结果记录，不自动重跑 |
| 输出 | `output.envFile`、`output.stateFile`、`output.resultFile` | 完整 env/state/result 都写入 git 忽略目录；真实执行路径应带同一个 runId |

参数完整且用户已经要求运行自动化测试时，直接生成本次执行专用 values 并执行：

```bash
python3 acp-test/acp_test.py \
  --values acp-test/values/values-<run-name>-<runId>.yaml \
  --step all \
  --yes
```

状态、日志、验证和报告查询不要再生成临时脚本，复用同一个 values/state：

```bash
python3 acp-test/acp_test.py --values acp-test/values/values-<run-name>-<runId>.yaml --step status
python3 acp-test/acp_test.py --values acp-test/values/values-<run-name>-<runId>.yaml --step logs --tail 200
python3 acp-test/acp_test.py --values acp-test/values/values-<run-name>-<runId>.yaml --step verify
python3 acp-test/acp_test.py --values acp-test/values/values-<run-name>-<runId>.yaml --step report
```

完整 Ares env 以 `KEY='value'` 形式渲染，可能包含平台密码、TOKEN 或节点密码，只写入 `acp-test/output/`；终端和 result/state 只输出脱敏内容。
