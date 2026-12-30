# ACP 单节点日志 PoC

发布包不含日志 Quickstart 安装包。只有在私有运行目录另行放入匹配的官方包后，4.4.1、4.4.2 和 4.5.1 的容器场景才会自动安装日志。4.5.2 不启用日志。

**ACP 4.5.1** 请使用[4.5.1 日志说明与独立演练入口](../../series/4.5/logging.md)。该版本从自身清单读取五个包，独立仓库推送，默认启用清单 v4.5.2 的本地盘 PoC。仅经离线模拟。

## ACP 4.4 系列

适用于 ACP 4.4.1 和 4.4.2 的 Global 新装日志。沿用官方 Quickstart v4.4.0 的 `files/ck-single/`。4.4.2 已实测默认启动、并行预取、并行推送和与 Prometheus 的执行时间重叠。在一次使用 v4.5.2 的受控试验中，官方脚本完成了存储和转发阶段。创建采集插件后 SSH 中断，未验收采集器、四卷最终绑定状态或端到端检索。

## 4.4.2 离线演练

在本目录执行 `python3 -B simulate.py`。需要 Python 3.9+、PyYAML、Bash、envsubst、sha256sum 和常用 Unix 命令。演练使用临时目录、虚构任务、模拟响应和随包附带的单节点 Quickstart，不需要登录、KUBECONFIG 或外网。

- 运行原版 install.sh 和 check.sh，解析实际渲染的资源，检查单副本、四卷容量、3 个订阅、3 个主题和转发配置。用模拟 kubectl 代替真实集群。
- 覆盖首次下载、缓存命中、目录复用、上传前缺包、错误版本、非内网来源、重定向越界、摘要不一致、损坏缓存、缺迁移任务，以及创建采集器后连接中断的只读恢复。
- 查询用例检查模拟响应中的唯一消息、命名空间和来源 Pod。404、空结果、只回显查询词或来自其他 Pod 均失败。未发送真实日志，也未确认线上查询路径或响应结构。

## 4.4.2 的受控兼容性试验

此节仅解释部署入口，离线演练无需创建任何任务标记。默认流程继续遵守官方验证范围。只有明确选择试验的 4.4.2、amd64、本地盘任务，才会让 v4.5.2 进入物料和安装流程。禁止其他版本或自动降级。

- 完整调度器可通过任务目录内 `logging-ck452.trial` 文件选择试验，文件内容必须与该任务号完全一致。预取、推送和安装共享该选择。手动分步入口也支持 `--trial-ck452`。独立跳板机模式不接受该参数。
- 推送前并行准备全部缺失物料并校验 Quickstart。任何一项失败，记录 `phase=prepare` 和缺失项，停止整批日志包推送。准备好物料后再执行并行推送，运行时网络或上传失败仍可能留下部分已推送项。
- 日志安装包统一从内网 `packages.invalid/example-bucket/` 获取。只复用同任务内有 mirror 回执且摘要匹配的包。缺失或损坏时查看 prefetch.json、push.json 的 failedArchives。禁止回退到客户门户、本机下载目录或其他版本。
- ClickHouse 精确文件为 `clickhouse-operator/v4.5/clickhouse-operator.stable.amd64.v4.5.2.tgz`。固定 SHA-256 为 `fbc09fc67235696a0fadec192083d3eae5aefe5351bc95dbf7df7201b20894e0`，与 4.5.1 共用同一个内网对象。
- 针对官方安装已完成、采集器已创建但连接中断的情形，任务模式的 `check` 允许通过 `--run-id` 和 `--job-access` 只复核，不重新推包、安装或建卷。仅当组件全部通过时才写入组件验收。真实写入和平台回查仍是独立步骤。

## 按目标版本查阅在线文档

1. 确认平台的实际版本和架构。对 ACP 4.4.2，按 [ACP 4.4 软件下载](https://docs.alauda.cn/container_platform/4.4/install/prepare/download.html) 和[平台安装说明](https://docs.alauda.cn/container_platform/4.4/install/installing.html)核对精确补丁清单。平台、扩展和 Quickstart 独立编号。
2. 按[日志 4.4 安装说明](https://docs.alauda.cn/logging-service/4.4/install/)依次部署全局 Log Essentials、存储和采集器。使用[单节点 Quickstart](https://docs.alauda.io/logging-service/4.4/install/fast-install-ck-single.html)时检查三个 Operator 的渠道、版本和来源。
3. 4.4.2 清单指定 log-api v4.4.6、log-agent v4.4.8、strimzi-kafka-operator v4.4.3、log-storage-operator v4.4.12、log-quickstart v4.4.0 和 clickhouse-operator v4.5.2。查看 [ClickHouse Operator v4.5.2 发布说明](https://docs.alauda.io/clickhouse/4.5/release_notes.html)时仍须遵守日志 Quickstart 对其依赖的兼容性要求。不能通过切换 ACP 版本或自行替换独立包解决。

### 两种 Quickstart 制品

在本次 4.4.2 实测中，内网清单包 `log-quickstart.amd64.v4.4.0.tgz` 的内层 Chart 只有 `files/quickstart/`，默认 Kafka 和 ClickHouse 副本数都是 3。官方单节点文档链接的 [alauda-log-quickstart-v4.4.0.tgz](https://docs.alauda.io/logging-service/4.4/alauda-log-quickstart-v4.4.0.tgz) 包含 `files/ck-single/`。两者的版本号相同、内容不同。单节点脚本固定使用后者并校验 SHA-256。未确认兼容的 Operator 前不要运行存储安装。

## 新建 Demo

4.4.1、4.4.2 和 4.5.1 的默认 Demo 和仅容器 Demo 随 Prometheus 自动启用日志，保留原来的 `default-demo.enabled` 标记即可，无需日志参数。仅 DevOps 和纯平台默认不增加日志。

Global 安装期间并行预取安装包。Global 验收后，日志分支与容器和 DevOps 同时开始，按平台状态推送缺失包，使用 Worker 本地盘。日志与 Prometheus 不互相等待，也不等 TopoLVM、应用、网关或镜像导入。整单成功需要本轮 `logging-acceptance.json` 通过。

在原始请求中可用 `loggingDeploy: false` 关闭日志。仅设置 `loggingPackages: true` 时只准备包。若编辑已生成的 spec，关闭日志时请同时将 `loggingPackages` 设为 false，仅准备包时将 `loggingDeploy` 设为 false。已提交的旧任务按原配置恢复。

并行推送时如遇包状态暂时为空，最多间隔 2 秒重查 10 次。持续为空时仍禁止按缺包处理。平台版本从 ProductBase 的 `spec.version` 或 `spec.productVersion` 读取，两个字段冲突时停止。4.4 新装环境可能只列出旧版本 Absent，或缺少日志存储条目。这时还要在目标集群中确认对应的 ModulePlugin 或 PackageManifest 明确返回 NotFound，才能推送清单里的精确包。推送后如果汇总表仍为旧版本，则核对目标版本的 ModulePlugin 和 ModuleConfig，或平台目录中对应渠道的 currentCSV。查询超时、无权限和版本冲突均停止。

**4.4 系列兼容性限制**
官方验证的 ClickHouse Operator 为 v4.3.x 和 v4.4.0（含热修复）。两份补丁清单分别列出 v4.5.1 和 v4.5.2，默认流程跳过这两个独立包。Quickstart 会在创建本地卷和安装实例前检查平台实际提供的 stable 渠道以及其他渠道是否出现 4.5+。仅复用已安装且就绪的兼容订阅。新装必须同时满足补丁清单和官方验证范围，不能用市场中的其他版本替换。目录缺失时会提示平台版本与冲突的清单包。请先向平台和日志团队确认兼容目录。其他 Demo 分支可以继续，但启用日志安装的整单需要日志组件验收通过。

## 本地目录

官方 [单节点 Quickstart](https://docs.alauda.io/logging-service/4.4/install/fast-install-ck-single.html) 推荐动态存储类。本项目用 [Kubernetes 静态本地卷](https://kubernetes.io/docs/concepts/storage/storage-classes/#local) 满足相同的四个 PVC，保留官方安装脚本和模板。这是本仓库的 PoC 适配，现场仍需验证 Kafka、ClickHouse 的卷绑定与目录写入。

- 在四 Worker Demo 中，日志优先选择 global-worker-03，Prometheus 优先选择 global-worker-04。启动时只在选择节点和记录结果时互斥，避开对方落点。首选节点不可调度或余量不足时选择其他可用 Worker。重试核对原节点、实例和容量，禁止自动迁移。
- 日志使用 `/cpaas/logging/<集群 UID>/vol-0` 至 `vol-3` 所在的本地文件系统，通常在系统盘。首次需要至少 28 GiB 可用空间，含 8 GiB 余量，至少 1.5 核和 5 GiB 可调度内存。目录由 root 隔离，供 Pod 在挂载后写入。不格式化磁盘，不占用或改动 /dev/vdb。
- 独立存储类 `acp-log-local` 使用 WaitForFirstConsumer 和 Retain，四个 PV 通过节点亲和性落在同一 Worker。使用独立名称，不更改默认存储类。遇到同名资源归属不符、旧数据、已释放卷或节点身份变化时停止。
- [poc.yaml](poc.yaml) 将 Keeper、Kafka broker、Kafka controller、ClickHouse 的 PVC 分别设为 2、6、2、10 GiB，合计 20 GiB。目录卷容量用于匹配 PVC，**不限制实际磁盘占用**。Kafka 队列保留 1 小时。ClickHouse 仍使用官方模板的日志 7 天、审计和事件 180 天策略，实际可保留时长取决于写入量。仅用于短期低流量演示，需关注系统盘余量。
- 旧任务若已用 TopoLVM 和 40 GiB 配置，请继续传 `--config dynamic.yaml`，不要直接切换已有数据卷。采集器默认目录为 /cpaas/data/nevermore，Alauda OS 需在首次安装前改为 /var/cpaas/data/nevermore。

## 暂停已有任务的日志安装

仅在明确要求暂停时，在该任务的 `submissions/<runId>/` 下放置 `logging-install.hold`。任务管理器下次进入 Demo 阶段时只准备包，不执行日志 Quickstart，其他模块继续。已启动的安装不会被中断。由于没有日志验收记录，任务管理器会保留未通过状态。确认兼容版本并获准继续后，移除该任务的暂停标记，使用原任务号恢复。这一标记不影响其他任务。

## 已有任务补装

在原部署环境的 `tools/acp-deploy-cli` 目录执行。命令复用任务的 SSH、Global kubeconfig 和已验收的实例台账。执行端需要 Python 3.9+、PyYAML 和 SSH，Global 节点需要 kubectl、bash、envsubst、tar、base64、sha256sum 和常用 Linux 工具。不会申请新机器。

```bash
# 只读检查，不推包、不建卷
python3 demo-kit/logging/quickstart.py preflight --run-id "$run" --job-access

# 仅在满足兼容性要求后执行
python3 demo-kit/logging/quickstart.py install --run-id "$run" --job-access --yes
```

该命令自动补齐缺少的包。需要分步准备时，可单独执行以下两条命令。push 会检查和复用已有包。

```bash
python3 demo-kit/logging/packages.py prefetch --run-id "$run" --yes
python3 demo-kit/logging/packages.py push --run-id "$run" --yes
```

### 先安装全局 Log Essentials

当存储后端的 Operator 尚未满足要求时，准备好包后可独立完成日志文档第一步。以下入口只操作精确版本的 log-api，不创建存储、采集器或整套日志验收记录。

```bash
python3 demo-kit/logging/quickstart.py essentials --run-id "$run" --job-access --yes
```

结果写入同一任务的 `logging-essentials.json`。默认自动安装无需单独调用此入口。

## 独立跳板机

独立包自带官方脚本包和必要的工具代码，不含现场任务、凭据或完整的 Demo 调度器。进入 `acp-4.4-logging/tools/acp-deploy-cli/demo-kit/logging/`。先在市场准备好扩展。跳板机需要上述 Linux 工具、Python 和 PyYAML，使用指向 Global 的单一 kubeconfig，且可通过 SSH 以 root 访问指定 Worker。将 WORKER_IP 设为该节点在 Kubernetes 中登记的 IPv4 内网地址。

```bash
export KUBECONFIG=/path/to/global.kubeconfig
python3 quickstart.py preflight --worker-ip "$WORKER_IP"
python3 quickstart.py install --worker-ip "$WORKER_IP" --yes
python3 quickstart.py check
```

预检只读。命令优先使用同目录的官方 tgz，也可指定 `--bundle /path/to/alauda-log-quickstart-v4.4.0.tgz`。仅使用固定 SHA-256 的单节点脚本包，文件缺失即停止。

## 安装和验收

1. 内网包站提供 log-api、log-agent、strimzi-kafka-operator 和 log-storage-operator。按目标补丁分目录预取，容器与日志共享四个准备名额。推送前核对 ProductBase 和已安装实例，仅对明确 Absent 的独立包执行 Violet show 和 push。推送与容器、DevOps 共享两个名额，初始化互斥。等待目标版本 Ready 和对应市场目录同步。
2. 核对节点与本地卷，安装或复用 Global 的 Log Essentials。等 log-api 进入 Running 后，官方 install.sh 安装三个 Operator、Keeper、ClickHouse、Kafka、主题、连接 Secret 和 PlatformLogForward。
3. 确认 CSV 成功及 platform-default 的 ClickHouse 输出 Ready 后安装 Standard 模式的 logagent，启用审计、事件、系统和工作负载采集。运行官方 check.sh，再检查四个本地卷、两个 ModuleInfo 和 nevermore Pod。端到端验收仍需在控制台检索新产生的日志。
4. 在 `submissions/<runId>/` 查看 logging-packages.log、logging-worker.log、dependencies/logging/、dependencies/logging-node.json 和 logging-acceptance.json。包准备 PASS 与组件 PASS 分开记录。恢复时按原任务、原账号和原配置执行。随机口令保存在部署机用户的 `~/.local/state/acp-log-quickstart/<集群UID>/credentials.json`，请安全保管，不上传。

[官方安装顺序](https://docs.alauda.io/logging-service/4.4/install/index.html) · [安装后验证](https://docs.alauda.io/logging-service/4.4/install/post-install-verification.html)
