# ACP Scenario Workflow

先读场景目录。未指定场景时默认使用 `quick-create-democluster`。显式指定的场景优先，未知或冲突的场景需澄清。缺少完整版本时询问版本。

## 默认创建 Demo 集群

个人配额为 48 核、96 GiB 内存、600 GiB 磁盘。默认 Global 包含 1 台 12C24G Master 和 4 台 8C16G Worker。每台系统盘 50 GiB。ACP 4.5 以下每台数据盘 70 GiB，Installer 使用 Master。4.5 起增加 1 台 4C8G 独立 Registry 作为 Installer 主机，全部 6 台的数据盘均为 50 GiB。两种方案都用满磁盘配额，创建前核对账号剩余量。

在 CLI 根目录执行 `python3 -B -m acp_deploy_common.scenario_policy 4.4.2`，将标准输出保存为本次提交的 spec.yaml。此命令仅生成计划。执行前检查系列 profile 和对应补丁的 AC 清单。Registry 不加入 Kubernetes，Console 入口始终使用 Master。默认场景不创建独立 Workload。使用旧版一主三工作节点 Workload 演示套件时需显式选择 `quick-create-acp`。



使用人需要先在云平台导入或准备操作系统镜像。给镜像名称或 ID 均可：场景选定后先查 `image-catalog.json` 中已有的 `imageName` / alias 映射；命中则使用 catalog 中的 `imageID` / `imageType`；未命中且未明确私有镜像时按公共镜像处理（公共镜像 name 与 ID 一致）；只有明确私有镜像但 catalog 未命中时才需要提供 imageID 或补充映射。

installer/core 包默认从 ctyun 内网仓库按大版本目录发现并精确匹配完整小版本 x86 tar 包；如需临时覆盖 profile 默认下载方式，也可以显式追加下载 URL 或 `wget/curl` 命令。

## 场景选择

当前目录包含以下场景。

- `quick-create-democluster` 为默认场景。
- `quick-create-global`：按 ACP 版本策略选择 OS（4.4 以下 Kylin V10 SP3，4.4 及以上 Kylin V11）、1 台 Global control-plane，不创建 Workload。
- `quick-create-acp`：默认 OS 按 ACP 版本策略选择，Global 1 master、Workload 1 master + 3 worker。
- `global-ha-haproxy`：默认 OS 按 ACP 版本策略选择；自动创建 Global 与 Workload 各一台 Ubuntu HAProxy、三台 Global control-plane、两台 Global worker、三台 Workload control-plane 和三台 Workload worker。Global 固定代理 443/6443/11443，Workload 固定代理 6443/11780/11781。

`global-ha-environment`（自建 VIP/HAVIP）和 `deploy-acp-with-plugins` 仅作为兼容场景保留，不列入默认菜单；`custom` 不套用内置场景默认值，必须显式描述 OS、Global、Workload、入口和插件意图。
- `global-ha-haproxy` 超出个人配额，仅保留模板。
- `global-ha-haproxy` 的 Workload 端口固定为 `6443/11780/11781`，监听地址和后端 IP 从单独创建的 Workload HAProxy 及三台 Workload control-plane 自动取得，不询问用户。两台 HAProxy 必须是不同实例，两个 `6443` 不得绑同一地址。每台 HAProxy 本身不是高可用集群。

必须抽取：

| 字段 | 来源 | 说明 |
|---|---|---|
| `osImage` | 用户输入 | 镜像名称或 ID；先查 image-catalog alias，未命中且未明确私有镜像时按公共镜像 ID 处理 |
| `acpVersion` | 用户输入 | 规范化为不带前导 `v` 的完整版本；取 `major.minor` 得到 `acpSeries`，用于选择 `profiles/acp/<acpSeries>.yaml` |
| OS compatibility | `scenarios/os-compatibility.yaml` | ACP 4.4 允许 Kylin V11 或 Ubuntu 22.04 LTS（内核 5.15.0-56-generic）；不兼容时在读取 profile 和检查凭据前停止 |
| `installerDownload` | 用户输入（可选） | installer URL 或 `wget ... -O ...` 命令；只作为 profile 默认 ctyun repository 下载的 URL 覆盖 |

不要追问固定项：Global/Workload 机器规格、必装插件、Global 名称、默认 Workload 名称。用户输入 `ACP 4.3.1` 或 `ACP v4.3.12` 时，分别保留完整版本 `4.3.1` / `4.3.12`，但都使用系列 profile `4.3.yaml`。读取后将 profile 中的 `<acpVersion>` / `v<acpVersion>` 展开为本次完整版本，因此 AC/violet、installer 包名和运行 values 仍分别使用 `v4.3.1` / `v4.3.12`，不得使用 `v4.3`。

## 必读文件

从 `tools/acp-deploy-cli/` 工作目录解析。按场景选择其一：

```text
scenarios/deploy-acp-with-plugins.yaml
scenarios/quick-create-democluster.yaml
scenarios/quick-create-acp.yaml
scenarios/quick-create-global.yaml
scenarios/global-ha-haproxy.yaml
scenarios/global-ha-environment.yaml
profiles/acp/<acpSeries>.yaml
instance-manager/image-catalog.json
haproxy/templates/haproxy.cfg.template
haproxy/values/haproxy-values.template.yaml
```

- `scenarios/deploy-acp-with-plugins.yaml`：ACP 常用插件环境的固定拓扑、阶段顺序和 NFS 默认策略。
- `scenarios/quick-create-acp.yaml`：快速测试环境按 ACP 版本策略选择默认 OS，使用单 master Global、单 master + 3 worker Workload 和 Global/Workload-only 阶段。
- `scenarios/quick-create-global.yaml`：快速 Global-only 环境按 ACP 版本策略选择 OS（4.4 以下 Kylin V10 SP3，4.4 及以上 Kylin V11）、单 16C32G control-plane 和仅 Global 阶段；ACP 完整版本必须由用户输入，扩展由用户能力计划显式决定。
- `scenarios/global-ha-haproxy.yaml`：天翼云两台 Ubuntu HAProxy（各 2C4G/40G），Global 443/6443/11443 与 Workload 6443/11780/11781 分开代理，并创建 Global 与 Workload 节点。
- `scenarios/global-ha-environment.yaml`：Global + Workload 双自建 VIP 高可用环境，默认 OS 按 ACP 版本策略选择，包含两组三 control-plane、两个 VIP 门禁和完整 Global/Workload 阶段。
- `haproxy/templates/haproxy.cfg.template` 与 `haproxy/render_haproxy_config.py`：HAProxy TCP 配置模板、运行时 IP 替换和本地校验。
- `profiles/acp/<acpSeries>.yaml`：ACP 版本差异，包括 installer/core 包下载方式、Kubernetes/CRI 仓库和版本、插件配置；ACP 4.0 系列使用 legacy `ait/kube-node` 与 `ait/cri-containerd` 仓库，后续系列按 profile 声明。生成 Global 下游 `platform-installer` values 时，编排器会按完整 ACP 版本加载该 profile，并把 profile 的仓库字段注入 `global.version.*`；不要仅修改场景 YAML 或依赖 `platform-installer` 的默认 `acp/*` 仓库。
- `instance-manager/image-catalog.json`：OS 镜像 ID、aliases、公开默认登录信息和创建后 SSH key 注入策略；不得把密码复制到 scenario 或运行日志。

如果对应 `major.minor` 系列 profile 不存在，停止并提示需要先新增该系列 profile；不要跨系列回退，也不要猜测插件配置。

## 默认展开

`quick-create-acp` 场景默认：

| 分组 | 数量 | 规格 | 系统盘 | 数据盘 |
|---|---:|---|---:|---:|
| Global master | 1 | 16C32G / `s2.4xlarge.2` | 50G | 无 |
| Workload master | 1 | 8C16G / `s2.2xlarge.2` | 50G | 1×50G |
| Workload worker | 2 | 16C32G / `s2.4xlarge.2` | 50G | 1×50G |

- 默认 OS 按 ACP 版本策略选择：4.4 以下 Kylin V10 SP3，4.4 及以上 Kylin V11；Global 和 Workload 均为单 master，不提供高可用 VIP。
- Global endpoint、Console `clusterHA/platformDomain` 和 installer host 使用 Global master IP；Workload API endpoint 使用 Workload master IP，keepalived 关闭，`vrid: 0`、`type: external`。
- 只执行创建 Global/Workload 云主机、部署 Global、创建 Workload 和验证；跳过 NFS 与 extensions。

`quick-create-global` 场景默认：

| 分组 | 数量 | 规格 | 系统盘 | 数据盘 |
|---|---:|---|---:|---:|
| Global control-plane | 1 | 16C32G / `s2.4xlarge.2` | 50G | 无 |

- 操作系统按 `os-compatibility.yaml` 的 ACP 版本策略解析：ACP 4.4 以下使用 Kylin V10 SP3，ACP 4.4 及以上使用 Kylin V11；再从 image catalog 解析对应 x86_64 公共镜像，不得固定使用单一镜像 ID。
- Global 名称固定为 `global`，control-plane 允许调度，workers 为空；master IP 同时作为 installer host、VIP 和 Console 地址，不提供高可用能力。
- installer/core 根据用户输入的完整版本，从 ctyun `acp/v<major>.<minor>/` 精确获取 `installer-core-v<完整版本>-x86.tar`。
- 不创建 Workload、NFS 或扩展。

`global-ha-environment` 场景默认：

| 分组 | 数量 | 规格 | 系统盘 | 数据盘 |
|---|---:|---|---|---|
| Global control-plane | 3 | 8C16G / `s2.2xlarge.2` | 50G | 每台 1 块 20G SATA |
| Workload control-plane | 3 | 8C16G / `s2.2xlarge.2` | 50G | 每台 1 块 20G SATA |

- 默认 OS 按 ACP 版本策略选择；用户可以用镜像名称或 ID 覆盖，但 ACP 4.4 允许 Kylin V11 或 Ubuntu 22.04 LTS（内核 5.15.0-56-generic）。
- Global 名称固定为 `global`，Workload 名称默认 `workload-1`；两个集群的 control-plane 均允许调度。
- 必须在运行时同时提供不同的 `globalVip` 和 `workloadVip`，两个 VIP 均不能与节点 IP 冲突。
- Global 使用 keepalived 自建 VIP，VRID `137`；Workload 使用 keepalived 自建 VIP，VRID `136`。
- 不创建 worker、NFS 或普通可选扩展。

`deploy-acp-with-plugins` 场景默认：

| 分组 | 数量 | 规格 | 系统盘 | 数据盘 |
|---|---:|---|---|---|
| Global master | 1 | 16C32G / `s2.4xlarge.2` | 100G | 无 |
| Workload master | 1 | 8C16G / `s2.2xlarge.2` | 50G | 无 |
| Workload worker | 3 | 8C16G / `s2.2xlarge.2` | 50G | 每台 2 块 20G |

默认运行标识：

- 每次 OS 适配先生成唯一 runId，格式 `<slug>-<YYYYMMDD-HHMMSS>-<4hex>`，例如 `osadapt-431-20260627-143012-a3f9`。
- Global、Workload、Extensions、API Test 的 values 文件和内部 output/state/generated/token/env/report 路径都带同一个 runId；执行命令必须显式传 `--values`。

默认集群：

- Global 名称固定 `global`。
- Global 单 master 默认允许调度，避免日志/监控等 Global 侧组件 Pod 因 master taint 无法运行。
- Workload 名称默认 `workload-1`。
- Workload keepalived VRID 默认从 `136` 开始；单 master 默认不启用 keepalived，endpoint 使用 master IP。
- SSH 默认 `~/.ssh/id_rsa` / `~/.ssh/id_rsa.pub`。

默认功能：

- monitoring：VictoriaMetrics，安装到 Global 和 Workload。
- logging 按 4.4 的 log-api、log-storage-operator、PlatformLogForward 和 logagent 顺序执行，详见 cluster-extensions-workflow.md。
- storage-nfs：NFS CSI，安装到 Workload。
- ACP CLI：Global 安装完成后默认安装并登录 `/usr/bin/ac`，session 使用 `apitest`，生成 10 年 `ACP_PLATFORM_TOKEN` env 文件。

## 阶段顺序

`global-ha-environment` 执行：

1. `credential-preflight`：检查 `CTYUN_RELAY_AK/CTYUN_RELAY_SK`、SSH key 和平台/AC/violet 所需 env。
2. `resolve-image`：未提供 `osImage` 时按 ACP 版本策略选择默认镜像；提供时按 image catalog 解析。
3. `create-global-instances`：创建三台 Global control-plane。
4. `create-workload-instances`：创建三台 Workload control-plane。
5. `notify-instances`：汇总两批机器后只发送一次机器开通通知。
6. `deploy-global`：使用 `globalVip` 生成唯一 runId 的 Global values，执行 Global 编排器全流程。
7. `create-workload-cluster`：使用 `workloadVip` 生成 Workload values，执行完整创建流程。
8. `collect-summary`：汇总 Global、Workload、Console 和访问文件路径。

该场景跳过 `prepare-nfs-server` 和普通可选扩展安装。

通用 `deploy-acp-with-plugins` 仍执行以下完整阶段：

1. `credential-preflight`：检查 `CTYUN_RELAY_AK/CTYUN_RELAY_SK`、SSH key和平台/AC/violet 所需 env。
2. `resolve-image`：使用 imageID 或 `image-catalog.json` 的 `imageName` / `aliases` 解析镜像；catalog 未命中且未明确私有镜像时按公共镜像 ID 处理；公开默认密码镜像创建后自动 `ssh-copy-id` 注入 key。
3. `create-global-instances`：创建 Global master。
4. `create-workload-instances`：创建 Workload master/worker，并为 worker 挂载数据盘。
5. `deploy-global`：生成 global-orchestrator values，先执行 `plan-only`，再通过 `deployment-job/deployment_job_manager.py start --values ... --run-id ... --yes` 启动后台 Worker；Worker 内部执行 `global_orchestrator.py --step all --yes`。其中 `download-installer` 默认在 Global 节点读取 ctyun 大版本目录 HTML，精确匹配 `installer-core-v<完整版本>-x86.tar` 并保存到 `installerHost.packagePath`；ACP 4.4 在 setup 前按 `acp-4.4-installation.md` 准备 8 个必需匹配包；基础安装关闭 `ac` 安装、登录和长期 token 生成，只有用户明确启用依赖模式时才执行。启动后立即报告 runId，按 SKILL.md 持续跟踪部署及验收。
6. `create-workload-cluster`：生成 workload values，执行 `workload_cluster.py --step all --yes`。
7. `prepare-nfs-server`：默认在 Workload master 准备 NFS server/export。
8. `install-cluster-extensions`：生成 cluster-extensions values，执行 `cluster_extensions.py --step all --yes`。
9. `collect-summary`：收集 Console 访问路径、Workload 状态、NFS 和插件状态。

## NFS 默认策略

默认使用 Workload master 作为 NFS server：

```yaml
storage:
  nfs:
    server:
      mode: node
      path: /nfs_data/int
    storageClass:
      create: true
      name: nfs-csi
      provisioner: nfs.csi.k8s.io
```

如果用户显式提供已有 NFS server，则可以覆盖默认 server address/path，但仍必须安装/验证 NFS CSI StorageClass。

## 版本 profile 维护

新增主次系列时，一并维护 `profiles/acp/<系列>.yaml`、`series/<系列>/contract.yaml` 和操作系统兼容策略。新增补丁时保留系列流程，增加本补丁 AC 包名清单。按[系列流程表](../tools/acp-deploy-cli/series/README.md)检查完整版本和清单。不要在场景目录保存执行副本。

- 系列号用于规划。部署使用完整补丁版本，替换 profile 中的占位符，禁止跨系列回退。
- 核对 Core、预装组件、Global 和 Workload 的 Kubernetes 与 CRI 仓库。可选 CLI 登录从本次管理员配置或授权环境变量读取凭据。
- 完整交付需要本补丁扩展清单和实测依据。先区分 Core 与扩展。只有需单独上传的扩展才要求下载清单提供包名。


## 中断询问条件

只在以下情况中断并询问用户：

- `osImage` 缺失，或 image catalog 无法唯一解析；
- `acpVersion` 缺失、格式不是至少包含 `major.minor` 的数字版本，或对应 `major.minor` 系列 profile 不存在；
- `downloadMode=url` 且 `installerDownload` 缺失；默认 `violet-ac` 下载不因 installer URL 缺失中断；
- `AC_ACCOUNT/AC_USERNAME/AC_PASSWORD` 缺失且用户选择了必须通过 Marketplace `violet ac` 解析包版本的扩展下载模式；
- `CTYUN_RELAY_AK/CTYUN_RELAY_SK` 缺失；
- 镜像登录/key 注入方式未知；
- 用户要求释放、删除或重建资源。

其余固定默认项直接展开并执行，不做逐阶段确认。
