# ACP 4.4.x 与 4.5.x 快速部署

发布包不含日志 Quickstart 安装包。只有在私有运行目录另行放入匹配的官方包后，4.4.1、4.4.2 和 4.5.1 的容器场景才会自动安装日志。4.5.2 不启用日志。

4.4.1、4.4.2、4.5.2 新任务默认并行启动容器、DevOps 和 [Mesh v2](../tools/acp-deploy-cli/demo-kit/servicemesh/README.md)，单独部署 Mesh 用 demoModules: [servicemesh]。4.5.1 默认容器和 DevOps。4.4.1、4.4.2 和 4.5.1 含容器的 Demo 自动预取并部署[单节点 ClickHouse 日志](../tools/acp-deploy-cli/demo-kit/logging/README.md)，与 Prometheus 并行，使用 Worker 本地盘，无需日志参数。整单验收还需核对 logging-acceptance.json。指定完整版本，用 python3 demo-kit/modules.py plan --version "$version" 检查组合计划。只装容器时使用 demoModules: [container]；只装 Java 使用 demoModules: [devops]。各 Demo 模式均保留启用标记。完整触发测试需设置 devopsAcceptance: full。4.5.2 不预取或部署日志。4.5.1 和 4.5.2 先读[独立仓库流程](../tools/acp-deploy-cli/series/4.5/README.md)，使用六机配置。以下五机示例仅用于 4.4.x。


本文以 4.4.2 为实测示例。4.4.x 表示系列范围，不能直接用作命令参数。快速入口共用 series/4.4 的策略和模板。部署时以任务 spec 的完整版本为准，按[系列流程](../tools/acp-deploy-cli/series/README.md)核对目标版本。

先查目标版本 Core 的产品清单和平台状态。4.4.2 的 MetalLB 插件、MetalLB Operator 和 Envoy Gateway Operator 随 Core 提供，无需单独下载或上传。已就绪的组件直接使用。需另行上传的扩展按完整补丁版本和架构从 AC 清单选包。

默认场景为 quick-create-democluster，使用 1 台 Master 和 4 台 Worker。4.4.x 的此场景默认 Kylin V11（`Kylin-Server_V11-x86_64`）。需要 44 核、88 GiB 内存、600 GiB 磁盘。只要预览时，执行第一步即结束。已有成功平台任务时，直接用原 runId 进入第三步。

### 1. 预览

在 field-acp-deploy/tools/acp-deploy-cli 下运行。先加载随包依赖。

```bash
version=4.4.2
python3 demo-kit/quick_demo.py plan --version "$version"
```

新建前按[账号检查](ctyun-relay-credentials.md)检查环境变量和资源归属。核实云端剩余配额、镜像目录、VPN、SSH 公钥及私钥，确认网络能访问 Relay、内网包仓库和目标节点。先用 instance-manager 的 list 核对远端实例，不能用空台账推断有配额。

### 2. 新建平台

仅在授权创建新环境时执行。下面的命令产生唯一任务号，记下输出。只要部署应用时不要重跑本节。

```bash
set -eu
umask 077
id="demo-$(date +%Y%m%d-%H%M%S)-$(openssl rand -hex 2)"
echo "$id"
mkdir -p "submissions/$id"
python3 demo-kit/package_guard.py "submissions/$id/dependencies" "$version"
python3 -B -m acp_deploy_common.scenario_policy "$version" > "submissions/$id/spec.yaml"
# 仅完整默认 Demo 启用，纯平台任务省略下一行
touch "submissions/$id/default-demo.enabled"
python3 deployment-job/deployment_job_manager.py start --spec "submissions/$id/spec.yaml" --run-id "$id" --yes
python3 deployment-job/deployment_job_manager.py status --run-id "$id"
```

首次查询后按[跟踪规则](operations-routing.md#部署进度反馈)使用 `status --run-id "$id" --wait-report`，一旦取得 globalAccess，立即在对话中给出控制台和本机登录文件链接。后台 Demo 同时继续执行。持续跟踪原任务到 success。核对 Installer、5 个 Ready 节点、8 个匹配组件、系统 Pod 和 Console。失败时用 [状态与恢复](safety-and-state.md) 排障。新建任务的管理员密码保存在本机任务目录，勿通过聊天发送。自行使用总 values 时，需在私有副本填写管理员密码。

### 3. 自动部署和验收

启用默认 Demo 时只提交一次 start。任务管理器在 Global 成功后立即执行 deploy-demo，持续持有任务锁，验收通过后整单才会成功。纯平台任务不启动 Demo。部署检查独立运行，保留各环节 2～30 秒的检查间隔，每 300 秒只读取本地记录并在对话中汇报。使用 --wait-report 等待，首次 Global 成功后继续同一命令直到任务结束。不要另起 Demo 进程。

镜像分发与存储、监控、网络初始化并行。通过镜像校验后，Web、配置和任务并行创建，存储及 HPA 应用分别等待自己的前置条件。应用关联暂缺时每 2 秒重查，最多等待约 60 秒。归属冲突、配置漂移、删除中或失败立即阻断。最终并行检查应用归属及集群资源快照，另保留网关外部访问和持久化验证。

```bash
python3 deployment-job/deployment_job_manager.py status --run-id "$id"
cat "submissions/$id/acceptance.json"
```

查看 `submissions/$id/progress.md`、`demo-worker.log` 和 `stage-timings.json`。若 deploy-demo 失败，在原 Worker 退出、核对现场并解决故障后执行 `python3 deployment-job/deployment_job_manager.py resume --run-id "$id"`，沿用已成功平台。相同任务、节点、版本、资源提交和计划下，保存上次记录至 attempts，复用已通过的应用和每个依赖分支的连续成功步骤。先处理失败原因，再恢复。若已通过的资源被人为更改，应先按分阶段手册修复，最终实时快照和应用归属仍须通过。仅给未包含 deploy-demo 阶段的既有成功平台补装时，使用 `python3 demo-kit/quick_demo.py deploy --run-id "$id" --yes --background`。交付前复核实时状态。只有当前 status 的 acceptance 为 PASS 时才交付本次 acceptance.json 里的 url。lastRecordedStatus 仅表示历史结果。实时检查失败时先恢复连接并重查。私网入口需要可达该子网的 VPN。依赖报告在 dependencies/result.json。网络、存储、任务、应用中任何一项未完成，都不能宣布整体完成。HPA 验收只确认可获取指标，不承诺负载演练。

## 自动排障与续跑

- 申请前核对 Core 和清单。默认流程在 Global 安装期间并发预取。预取失败时运行 `python3 demo-kit/demo_resources.py --profile web` 从公开 GitHub 重新下载全部 Web 资源。每次部署和续跑均重新下载。`--check` 仅供本地诊断，不可用于部署。默认应用只用 Nginx 和 BusyBox。需补装的扩展包缺失、架构错误或版本不匹配时停止，不得用公网镜像补齐。
- 依赖安装参见[4.4 标准步骤](../tools/acp-deploy-cli/demo-kit/container/dependencies.md)。先看任务目录下的 `dependencies/*-actions.json` 和 `result.json`。预取会生成 `internal-packages.json`，上传前按分支复核版本与地址。检查 `imageErrors` 及平台仓库可达性，不覆盖原有任务。
- GatewayClass 创建和 Gateway 编程有延迟，自动轮询约 10 分钟。保留 HAVIP 绑定、MetalLB 宣告、外部 HTTP 验收。存储仍检查裸盘归属、默认类、项目标签、PVC 绑定和重建后读写。失败沿用原任务号，按分阶段手册恢复，不重新申请机器。
- 回收时 HAVIP 查询返回 HTTP 200、业务码 900 且错误码为 Openapi.Havip.NotFound 也视为已删除。其他业务错误不放行。


### 4. 会话恢复与计时

任务编号遗失时，`status --latest` 优先查找当前目录中最新的运行任务，否则返回最新记录。确认编号后使用 `status --run-id "$id" --wait-report`。此命令仅读取任务状态。命令行及对话重连不影响还在运行的后台进程。

返回的 elapsed 包含总时长 wallSeconds、扣除时长 excludedSeconds 和有效时长 effectiveSeconds。统计仅扣除能从事件确定的失败到续跑间隔，以及通过完整安装日志校验的云端结束到本机恢复确认之间的等待。重叠区间合并，正常云端执行时间保留。没有记录的限额和网络延迟不会凭空估算。

当 Installer 端口已关闭且回执仅标记为控制台可达时，验收会从本次 Master 检查安装日志的时间范围、顺序和全部 0 至 12 步成功记录。缺少或混有失败记录会阻止交付。仍需实时通过节点、组件和控制台检查。CSI 注册延迟时按节点等待，超时列出仍未注册的节点。
