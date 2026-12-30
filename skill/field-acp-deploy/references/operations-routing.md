# 平台创建与运维细则

以下命令在工具目录执行。

## 系列规划和预检

按 [系列流程表](../tools/acp-deploy-cli/series/README.md) 区分 4.0 至 4.5。版本咨询只需运行 `python3 series-plan.py 4.4` 等本地规划命令。实际场景选定后用完整版本运行 `python3 series-plan.py 4.4.2 --check`。完整发布套件用 `--delivery`。检查失败先补齐本版本输入，避免空开机器。profile-only 仅代表本地配置，不能报告为现场通过。

## ACP 4.4.x 全套演示

用户指定 quick-create-acp 4.4.2 并需要容器和 DevOps 全部演示时，先使用 [本地演示套件](../tools/acp-deploy-cli/demo-kit/devops/README.md)。已有本次运行 ID 时按阶段恢复，避免重复开机。检查 GitHub 读取权限、台账、平台状态和网络。交付前复核真实行为报告、流水线日志、扫描门禁和可达入口。完整 CI/CD 以 [delivery-live](../tools/acp-deploy-cli/demo-kit/devops/delivery/README.md) 为准，核对 GitLab 提交、质量门禁、制品、Harbor 摘要、实际部署和页面版本。acp-demo-delivery 仅验证基础连接。只要求创建平台时使用原场景。其他版本需要重新匹配清单与组件。

## 新建 ACP

1. 先读场景目录。未指定场景时默认使用 `quick-create-democluster`。显式指定的场景优先，未知或冲突的场景需澄清。缺少完整版本时询问版本。 见[场景目录](../tools/acp-deploy-cli/scenarios/catalog.yaml)。个人配额为 48 核、96 GiB 内存、600 GiB 磁盘。默认 Global 包含 1 台 12C24G Master 和 4 台 8C16G Worker。每台系统盘 50 GiB。ACP 4.5 以下每台数据盘 70 GiB，Installer 使用 Master。4.5.x 增加 1 台 4C8G 独立 Registry，Installer 仍在首台 Master，个人配额实验低于官方磁盘要求，全部 6 台的数据盘均为 50 GiB。两种方案都用满磁盘配额，创建前核对账号剩余量。 按场景流程生成版本对应的 spec。
2. 读取选中场景和 [场景流程](scenario-workflow.md)。应用场景默认值，一次收集缺少的 requiredInputs。自定义场景按 requiredIntentGroups 明确拓扑、入口和插件，生成结构化 spec。按目录 resourceQuota 统计所有主机 CPU、内存、系统盘和数据盘，超额时停止并列出差额。
3. 去掉版本前缀 v，按 [OS 兼容表](../tools/acp-deploy-cli/scenarios/os-compatibility.yaml) 校验，再按主次版本读取 profiles/acp/ 下的 profile 和 series/ 下适用的系列契约。安装包使用完整补丁版本，禁止跨版本替代。4.4 先读 [安装要求](acp-4.4-installation.md)，setup 前准备必需的 8 个匹配包。可选扩展、Demo、ac 登录和长期令牌按需启用。
4. 按 [参数契约](values-contract.md)、[部署流程](deployment-workflow.md) 和 [状态与恢复](safety-and-state.md) 生成本次 runId 对应的 spec 或 values。以 template 为源，保留 example。临时 spec 放入 CLI 下的独立提交目录，禁止写入内置 scenarios/。创建云主机前按 [Relay 配置](ctyun-relay-credentials.md) 检查凭据是否齐备，不输出其值。核对镜像目录、SSH 公钥和全部节点的命令依赖。
5. Global 名为 global。单控制面默认使用节点 IP。global-ha-haproxy 使用两台独立代理，Global 和 Workload 各一台，每台仍是单点。使用本次实例结果填入地址，不把普通私网 IP 当作 VIP。

## 启动、查询和验收

明确授权部署且参数完整后，按输入选择一种后台入口。

| 已有输入 | 校验和启动 |
|---|---|
| Global 节点和 installerHost 已确定 | 对总 values 执行 global_orchestrator.py 的 plan-only，通过后用 deployment-job/deployment_job_manager.py start --values FILE --run-id ID --yes |
| 需创建机器、解析动态地址或编排 Workload | 本地校验含完整 acpVersion 的场景 spec，用 deployment-job/deployment_job_manager.py start --spec FILE --run-id ID --yes。Worker 取得真实地址后生成 values，再执行 Global plan-only |

启动后报告场景、版本、资源总量、校验阶段、runId 和状态。查询“部署状态 ID”或“部署日志 ID”使用 Job Manager 的 status 或 logs，输出脱敏摘要，不重新提交安装。中断后仅在用户要求且 resume 校验通过时恢复。用户只问状态时返回单次快照。用户要求部署时默认持续跟踪，除非明确要求只提交或停止跟踪。

### 部署进度反馈

- 首次查询后循环执行 `python3 deployment-job/deployment_job_manager.py status --run-id "$runId" --wait-report`。命令读取本地台账，在提交后的下一个五分钟刻度、Global 首次成功或任务终止时返回。每次返回立即在当前对话发送进度，接着等待下一次。禁止额外 sleep 或另起远程验收。后台文件不会自行发送聊天消息。
- 首次取得本次 globalAccess 时，立即在当前对话单独发送 Global 登录方式。用 consoleUrl 作为完整可点击链接，accessFile 作为本机管理员账号及密码文件的绝对路径链接，提醒连接 VPN。文件为空时说明需核对文件权限，禁止回显密码或借用历史任务。根据 demoStatus 说明实际进度，继续跟踪原 Worker，无需用户回复。此后恢复普通 status，不重复发送登录信息，不重置五分钟节奏。仅有 Global 验收通过时不能宣称 Demo 已完成。

- 预检开始即发首报，提交成功报告 runId、版本和实际系统镜像。按 timings 汇总已完成、进行中、阻塞项和耗时。失败后排障期间继续按原刻度手动汇报。验收 PASS 且任务 success 后立即交付，无需另跑 quick_demo.py status。
- **每 5 分钟在当前对话主动汇报一次**，按起点后第 5、10、15 分钟依次安排，覆盖预检、创建、安装、排障、Demo 和验收。即使没有变化也要报告。阶段切换、异常、需要用户操作时及时加报，不重置定时节奏。同一时刻合并消息。长命令使用后台执行或分段等待，避免错过汇报。结束时立即交付并停止定时反馈。
- 每次简报格式为「[时间] 累计 [耗时]｜已完成 [阶段及耗时]｜当前 [步骤及已用时间]｜下一步 [操作]」。无变化时注明最近一次核实结果，查询失败时标明状态待核实，不猜百分比或完成时间。
- **逐环节记录耗时**。预检前建立本次独立运行目录，在其中维护 `stage-timings.md`，关联 runId。每个实际阶段开始、结束、失败和重试时即更新，运行中每次汇报刷新。包括预检、开机、下载、初始化、平台安装、扩展、各 Demo、流水线各任务和验收。使用下表，每次重试另起一行，恢复时沿用原记录。仅保存脱敏信息。

| 阶段 | 尝试次数 | 开始时间 | 结束时间 | 耗时 | 状态 | 时间来源 |
|---|---|---|---|---|---|---|
| [名称] | 1 | [含时区日期时间] | [时间或进行中] | [分秒] | [结果] | [事件或观察] |

- 优先取阶段事件、状态文件或 Tekton 实际起止时间。仅有轮询观察时间时标注约值，无法确认时写未知，跳过单列。进行中按当前时间减开始时间计算。总耗时从预检开始到结束，包含等待和重试，不能累加并行阶段。耗时汇总和记录链接放入运行报告，默认不附在 Demo 访问回复中。
- 连续 10 分钟无可见进展时核对脱敏日志和实际子任务进度。查询失败先重查，持续失败、Worker 异常退出或状态未知时说明最后已知状态与阻塞点，不能据此重建、重提或自动 resume。
- 已启用默认 Demo 的任务由 Worker 在平台成功后立即启动演示并验收，汇报周期不参与调度。独立脚本和流水线按其实际进程、资源状态、PipelineRun 和测试报告跟踪，沿用相同反馈节奏。全部验收后按反馈模板交付。失败时先诊断，无法继续时列出已完成、未完成、原因和所需操作。
- 后台 Worker 与对话跟踪分开。短连接入口需通过已配置的跟踪机制接续。无法持续跟踪时明确告知限制、runId 和查询方式，不承诺离线推送。

按 [验证与排障](verification-and-troubleshooting.md) 检查 installer Success、预期节点及 Ready、ClusterModule、版本要求的 ModuleInfo、AppRelease、系统 Pod 和 Console 实际响应。分别记录登录验证和各阶段状态，未验证项单列。交付 Console 地址和授权访问方式，不展示密码、密钥、令牌或 kubeconfig。外部通知需获得授权，执行前核对通知配置和内容。

每次 Demo 部署、重建或发布后，必须按[简短反馈模板](demo-handoff.md)交付。默认每个应用只给一条可点击的完整 URL。选中服务暴露时以实测 Gateway 首页为准，NodePort 仅供排障，禁止让用户查 IP 或拼地址。

## 已有环境及可选能力

- **业务集群**按 [Workload 流程](workload-cluster-workflow.md) 从 Global 继承 Kubernetes、CRI 和仓库策略，分别核对节点、入口和业务集群状态。
- **扩展**先读 [能力依赖](capability-dependency-workflow.md) 和 [扩展流程](cluster-extensions-workflow.md)。按 cluster-extensions/catalog/extensions.yaml 中的类型和状态区分 ModuleInfo、Subscription 和仅上传项。按完整版本清单解析包，只有用户允许时才回退 Marketplace。
- **Demo**按用户点名的功能选择，未指定范围时沿用表中默认项。自动展开子项并按 containerDemoIds 去重，不逐个询问资源。用 [选择表](demo-selection.md) 和 [目录](demo-catalog.yaml) 运行 demo-plan.py。4.4 按 [Demo 流程](../tools/acp-deploy-cli/demo-kit/container/deployment.md) 执行。容器资源交给 acp-container-demo-automation，demo-deploy.py 只编排服务暴露和 Gateway 路由。检查实际后端、外部地址与 HTTP 请求。
- **DevOps**按 [4.4 操作说明](../tools/acp-deploy-cli/demo-kit/devops/runbook.md) 验证应用实例、迁移任务和实际行为。Operator 就绪不能替代应用或流水线验收。
- **平台 API 测试**按 [测试工具说明](../tools/acp-deploy-cli/acp-test/README.md) 生成测试配置、同步 Ares 镜像、运行测试并导出报告，区分工具退出状态和测试用例结果。
- **对象存储**按 [ZOS 说明](ctyun-zos-openapi.md) 核对目标 bucket、区域和权限。
- **清理**按[复盘与清理](operations-review.md)优先用 acp-cleanup/archive_runs.py 预览历史归档。可丢弃的产物用 acp-cleanup/cleanup_runtime.py 预览范围，明确要求清理后才加 --yes。远端释放需单独确认，按远端 description 的 owner/team/by 与 team_owner 核验归属，不能仅依赖本地台账。
