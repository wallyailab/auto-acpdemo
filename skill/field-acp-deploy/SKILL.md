---
name: field-acp-deploy
description: 按场景部署和验收 Alauda Container Platform（ACP）Global 或 Workload 集群，管理扩展、服务暴露、DevOps 依赖和平台 API 测试。也用于跨模块 Demo 规划、部署状态查询及本地运行产物清理。
allowed-tools: Read, Write, Edit, Bash, Glob, Grep, AskUserQuestion, TaskCreate, TaskUpdate, TaskList
---

# ACP 环境与演示

发布包不含日志 Quickstart 安装包。只有在私有运行目录另行放入匹配的官方包后，4.4.1、4.4.2 和 4.5.1 的容器场景才会自动安装日志。4.5.2 不启用日志。

公开模板仅用于离线规划与资源下载。真实部署先按仓库根目录 README 运行 configure.py，切换到生成的私有副本。禁止将运行目录上传。

当前仅适配 4.4.x、4.5.x。新建默认 Demo 在 4.4.1、4.4.2、4.5.2 同时选择容器、DevOps 和 [Mesh v2](tools/acp-deploy-cli/demo-kit/servicemesh/README.md)，4.5.1 保留容器和 DevOps，平台通过后自动并行启动。4.4.1、4.4.2、4.5.1 选择容器时还会自动安装单节点 ClickHouse 日志，使用 Worker 本地盘，与 Prometheus 并行，日志验收通过后整单才能成功。其他补丁先核对清单和套件。4.4.1 仅经离线验证。[4.5.1 日志](tools/acp-deploy-cli/series/4.5/logging.md) 仅做离线验证，清单中 ClickHouse Operator v4.5.2 超出官方验证范围。4.5.1 和 4.5.2 需独立 Registry，按 [4.5 流程](tools/acp-deploy-cli/series/4.5/README.md) 核对第六台机器和实验磁盘限制。

所有 Demo 预置镜像均通过 GitHub 分发。4.4.x 系列共用镜像准备流程，按资源锁校验镜像，平台使用目标补丁对应的安装包。新增镜像需登记名称、平台、OCI 摘要和文件 SHA256。每份镜像独立完整，所需运行工具在发布前放进镜像。禁止分片、LFS 指针、在目标节点构建或安装工具来补齐镜像。发布前用 release/test-oci.sh 逐个导入并实际运行。节点仅用现有 containerd 和 CRI 验收。镜像冲突、摘要错误或运行时不可用时明确报错，禁止回退公网。流水线现场构建的应用版本仍发布到 Harbor。

资源由公开仓库 [auto-acpdemo 资源分支](https://github.com/wallyailab/auto-acpdemo/tree/4.4.2) 提供。新部署机需安装 Git 并可通过 HTTPS 匿名读取该仓库。新任务从 GitHub 获取资源。同一任务若已完成预取，按本任务下载回执及资源锁复用，缺失时重新下载。Web 使用 web。Java 示例源码在 demo-kit/devops/java，工具和构建镜像来自对应官方安装包。无须预置缓存，下载或校验失败即停止，禁止回退本地副本。凭据只在部署环境提供，禁止提交真实密钥或渲染后的 Secret。

维护 ACP-AUTODEMO 时按用户通知更新 GitHub。维护者在源项目核对镜像清单和配套文件，配置与脚本仅随 Skill 发布后运行 `python3 release/sync_demo.py --push`，核对远端 4.4.2 分支和本地锁后再打包验证。普通部署只读仓库。

所有 Demo 的插件与 Operator 统一经过 `cluster-extensions/cluster_extensions.py`。新 Demo 声明精确 `acpVersion`、目标集群和文档要求的依赖，包名不同才填 `package.appID`。按依赖顺序分批执行，前置实例验收通过后再装下游。

1. 按目标补丁版本核对 Core、ProductBase 和目标集群。已安装且版本、状态匹配时复用，包 Ready 时仍需安装并验收。
2. Core 不单独推送。未列独立包时检查平台目录和安装文档，禁止猜包、跨版本借包或从公网补平台镜像。
3. 仅明确 Absent 且有唯一匹配的独立包时，从内网取包，执行 Violet show、push，等待对应版本 Ready。无法确认时报告组件名和原因。
4. 随包提供 4.4.1、4.4.2 和 4.5.1、4.5.2 的产品索引。同系列补丁沿用现有流程。缺少目标版本的产品索引时，在 CLI 目录执行 `python3 demo-kit/index_product.py /路径/installer/res/product.yaml`，配套放入 `references/acp-<版本>-package-manifest.txt`，并复核该版本安装文档。索引覆盖范围不代表已有全部实例模板。

先判断是新建、在已有环境补装、查询状态，还是只做计划。命令在本 skill 的 `tools/acp-deploy-cli/` 下执行。日志扩展包只允许从内网仓库下载，不使用客户门户、本机下载目录或旧任务包。物料失败时列出 failedArchives，停止本批日志推送。日志部署前按目标产品版本查阅在线安装说明、所需物料和兼容性。若文档按系列发布，使用对应系列文档，再与完整补丁清单和现场目录逐项核对。不同产品分别按自身版本查阅，禁止从其他 ACP 系列借包。只做计划时禁止申请资源。

## 4.4.x 单集群 Demo 磁盘规划

仅适用于新生成的 quick-create-democluster 4.4.x 任务。1 台管理节点与 4 台 Worker 各分配 50 GiB 系统盘和 70 GiB 数据盘，共 600 GiB。管理节点的 /dev/vdb 专用于平台 MinIO 仓库，四台 Worker 的 /dev/vdb 继续由 TopoLVM 管理。不要使用通用的自动选盘挂载参数。

节点初始化后、启动安装器前，prepareMinioDisk 核对实例 ID、IP、控制面角色及设备。仅在实际部署时对未占用、无分区、无签名的标准新建 70 GiB 裸盘创建 XFS，使用 UUID 写入 /etc/fstab，挂载到 /cpaas。标准新建任务跳过全盘逐字节扫描和重复容量核对。已有正确挂载直接复用。若仅挂载丢失且持久化配置完全匹配，可在目标为空且没有现存 MinIO 时重新挂载。标准新建流程以 mount 成功为准，不重复验证挂载。平台与 Mesh 包准备成功后使用 `--skip-check-artifacts` 跳过安装器制品检查。4.4 自动流程按下载、推送、导入和挂载退出码推进，不追加文件遍历或挂载复验。明确失败或连接中断按原阶段恢复。保留异步就绪等待及业务验收。

发现已有数据、配置冲突、盘符或容量不符、读取失败时停止，不自动清盘、迁移或选择替代设备。已安装集群和旧任务不自动改盘。旧任务若未生成磁盘策略，须在安装前重新渲染 Global values 并核对 installerHost.demoMinioMasterID。存量仓库迁移需单独授权并校验备份。

## 容器应用入口

默认通过 ACP **Applications（应用）** 创建。每个 Demo 作为一个 Application，将 Deployment、Service 等作为 componentTemplates 一次提交。默认五项为 acp-demo-web-basic、acp-demo-config-secret、acp-demo-jobs、acp-demo-stateful-storage、acp-demo-hpa。按依赖分支并发提交。Workloads 用于查看底层实例和排障。独立 RBAC 和平台基础设施按原流程处理。

仅用户明确要求原生工作负载时，独立入口才设置 acp.deployment_mode 为 workloads。Applications 接口异常、组件不支持、同名组件脱离应用或归属不符时停止该项，禁止回退直建 Deployment 或自动接管旧资源。交付前核对应用及全部组件归属，并完成原有功能验收。既有 Workloads 迁移须单独规划，避免影响服务及持久卷。

## Demo 模块选择

先读[模块入口](tools/acp-deploy-cli/demo-kit/README.md)和[Java 工具链](tools/acp-deploy-cli/demo-kit/devops/README.md)。4.4.1、4.4.2、4.5.2 默认 demoModules 为 [container, devops, servicemesh]，只部署 Mesh 用 [servicemesh]，默认同时安装 [Kiali](tools/acp-deploy-cli/demo-kit/servicemesh/README.md)。Kiali Operator 和 Multus 并行，Istio 就绪后控制台与灰度路由并行部署。验收查看 mesh-acceptance.json，持续流量由 client 自动生成，普通和灰度请求按 4 比 1 循环。向用户提供 graphURL、kialiURL 和 http200RPS。用户要求页面验证时登录 Kiali 核对两个版本的连线和成功率，保留 default-demo.enabled。只选容器时显式设置 [container]。只选 Java 时设置 [devops] 并保留标记，跳过容器 HAVIP 和 Web 预取。用户要求完整触发验收才启用 devopsAcceptance: full，已有平台补装时使用 --full-acceptance。纯平台任务不写标记。已有环境按目标版本和原任务号补装指定模块，不重复申请服务器。容器与工具链同时调度，存储依赖按就绪状态放行。每个包单独工作目录，容器扩展最多四路准备，两个模块合计最多两路推送，初始化互斥。按 web-ready、java-acceptance 分别报告入口，直到整单结束。

## TopoLVM 安装与交付

按[存储安装顺序](tools/acp-deploy-cli/demo-kit/container/dependencies.md)先核对节点与安装包，再安装 Storage Essentials，经 StorageFoundation 启用 TopoLVM，创建 StorageCluster，最后配置存储类和 PVC。控制台需要 acp-storage/acp-storage-operator 和 nativestor-system/topolvm-operator 两个同名订阅。禁止追加 -subs 或直接创建底层 TopolvmCluster。验收须核对管理层、设备、卷读写和 Local Storage 页面。发现旧订阅时先核实已有卷和资源归属，不自动删除或重装。

## 处理会话中断

用户要求继续时先在原部署目录执行 `python3 deployment-job/deployment_job_manager.py status --latest`。核对 runId、工作进程和阶段。若有多个任务，优先使用会话中已确认的编号。进程仍在运行则继续跟踪；失败时先查最后一项错误，再用原任务恢复。禁止通过新建任务处理连接中断。网络中断时保留任务，恢复后核对现场和安装证据。除非明确授权，禁止回收资源。

## 默认 4.4.x / 4.5.x Demo

参见[脚本、动态文件与人工检查清单](references/automation-coverage.md)。节点初始化沿用包内 init.sh。按麒麟流程检查 runc 归属，使用 lsblk 获取分区编号，初始化后由 Global 编排检查所有节点 SSH 恢复。

1. **核对目标。** 用户要一套新 Demo 时，默认场景为 `quick-create-democluster`。两个系列默认使用 Kylin V11，提交前核对预览和 spec 的 imageName，向用户报告。不得静默切换系统。已有本次任务则沿用 runId，避免重复开机。仅创建平台时止于平台验收。其他版本或明确指定的场景见[平台运维细则](references/operations-routing.md)。
2. **离线预检。** 组合计划执行 `python3 demo-kit/modules.py plan --version "$version"`。容器检查执行 `python3 demo-kit/quick_demo.py plan --version "$version"`。按[场景流程](references/scenario-workflow.md)和[凭据说明](references/ctyun-relay-credentials.md)核对云账号、资源归属、剩余配额、SSH 密钥及网络。用完整补丁版本，禁止混用包。
3. **创建平台。** 完整默认 Demo 须在 start 前创建 `submissions/$id/default-demo.enabled`，纯平台任务不创建。包含容器时，实例网络信息返回后同阶段申请并绑定 MetalLB HAVIP。Global 安装期间从 GitHub 预取 Web 镜像，同时从内网预取独立扩展包。推送扩展包前仍需核对 Absent。按[快速部署](references/quick-start.md)生成独立 spec 并通过任务管理器启动。持续跟踪平台安装和演示验收，进度反馈沿用[跟踪规则](references/operations-routing.md#部署进度反馈)。仅查询时返回快照，不重提任务。
4. **自动部署与跟踪。** 启用默认 Demo 后，任务管理器在 Global 验收成功后立即执行同一任务的 `deploy-demo`，直至 Demo 验收完成。无需 Agent 二次启动。首次查询后按[跟踪规则](references/operations-routing.md#部署进度反馈)持续使用 status --wait-report，每五分钟在当前对话主动发送进度，跨阶段和排障时不重置计时。若提前收到里程碑，发送后立即继续等待原定时间点。即使阶段没有变化，也要说明等待对象和已耗时。首次收到 globalAccess 时立即在当前对话给出完整可点击的控制台 URL、登录文件链接和 VPN 提示，说明 Demo 继续部署。不要等待五分钟或最终验收，不展示明文密码，不等待用户确认。后续每 300 秒只读汇报，部署阶段由程序独立推进。失败后核对任务状态和日志，按[快速部署](references/quick-start.md)恢复。这一步会初始化标准新建的 Worker 数据盘、部署并验证默认应用和网关、重建演示用有状态 Pod。中断后检查本次台账与现场状态，再按[分阶段手册](tools/acp-deploy-cli/demo-kit/container/dependencies.md)恢复。
5. **按实测交付。** 组合任务核对任务成功、module-status.json、容器 acceptance.json 及 Java 发布版本验收。启用日志时还要核对本轮 logging-acceptance.json。只交付通过的模块，单项成功不等于整单成功。单选时只核对所选模块。

## 按需处理

| 请求 | 入口 |
|---|---|
| 只部署指定功能 | 复制[选择表](references/demo-selection.md)，用 demo-plan.py 生成本次计划，按[依赖流程](tools/acp-deploy-cli/demo-kit/container/dependencies.md)执行，保留用户选项 |
| 已有 ACP 上的独立应用 | [容器演示 skill](../acp-container-demo-automation/SKILL.md) |
| 单独安装扩展或业务集群 | [扩展](references/cluster-extensions-workflow.md) · [Workload](references/workload-cluster-workflow.md) |
| 容器与 DevOps 并行部署 | [组合入口](tools/acp-deploy-cli/demo-kit/README.md)，限 4.4.1、4.4.2、4.5.1 和 4.5.2 quick-create-democluster |
| 准备日志组件或补装日志 | [单节点 ClickHouse PoC](tools/acp-deploy-cli/demo-kit/logging/README.md)，4.4.1 / 4.4.2 / 4.5.1 默认容器 Demo 自动预取并部署日志，随 Prometheus 并行，使用 Worker 本地目录。仅准备包时用 loggingPackages: true。已有任务按原任务号补装 |
| 状态、排障、清理 | [状态与恢复](references/safety-and-state.md) · [验收](references/verification-and-troubleshooting.md) · [清理](references/operations-review.md) |

任何输出都不展示凭据。释放云资源、清理共享对象和外发通知需明确授权。遇到未覆盖的版本或配置冲突，先报告差异，不套用历史地址或未经核对的配置。

仅 Demo 业务镜像可来自公网。平台、插件、Operator 和关联镜像必须来自对应安装包。按[4.4 标准步骤](tools/acp-deploy-cli/demo-kit/container/dependencies.md)执行。缺少 Violet 时从内网包站获取，先验包和上传再安装实例。缺包时阻断，禁止用公网镜像修补。失败按[自动排障与续跑](references/quick-start.md#自动排障与续跑)处理，不跳过验收。
