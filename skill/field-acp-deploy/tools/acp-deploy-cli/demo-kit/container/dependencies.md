# ACP 4.4.x Global 演示依赖与验收

适用场景为 quick-create-democluster，单 Master 和 4 台各有 70 GiB 裸数据盘的 Worker。命令在 tools/acp-deploy-cli 下运行。使用已有部署 runId。不要为了补装组件执行 demo-kit/run.sh all。

默认全流程优先使用[快速部署](../../../../references/quick-start.md)。以下命令供自定义范围和分阶段排障使用。

1. 读取本次平台任务的 spec 和实例台账。确认本地能访问控制台、Worker SSH、包仓库和天翼云 Relay。通过环境变量加载 Relay 凭据。不得把凭据写入配置或报告。
2. 按容器 skill 创建业务项目和带 cpaas.io/project 标签的命名空间。将容器配置保存在 submissions/$id/env.yaml，acp.cluster 填 global。确认 endpoint、project、namespace 与部署目标一致。先预检并提交计划中的无依赖应用，尤其是 acp-demo-web，确保 Service 80 对应 Pod 8080 和就绪的 EndpointSlice。不要因 PVC 或 HPA 缺少依赖而删除选择项。
3. 使用本次选择表生成完整计划，再运行以下命令。选择文件和项目名应与本次配置一致。

```bash
set -eu
dir="submissions/$id"
python3 demo-plan.py --catalog ../../references/demo-catalog.yaml \
  --selection ../../references/demo-selection.md --project acp-demo-project \
  --namespace acp-demo-workloads --output "$dir/plan.yaml"
python3 demo-kit/global-demo.py "$id" deploy
```

### 4.4 标准步骤

1. 按 [Core 与扩展](https://docs.alauda.io/container_platform/4.4/overview/core-and-extensions.html)和[安装包准备](https://docs.alauda.io/container_platform/4.4/install/prepare/download.html)区分来源。4.4.2 版本依据保存在 [Core 元数据摘录](../core-4.4.2.json)和 [AC 下载清单](../../../../references/acp-4.4.2-package-manifest.txt)。Gateway API v4.4.13 属于安装时准备的八个必需扩展，先核实其 ModuleInfo。
2. 按[插件](https://docs.alauda.io/container_platform/4.4/extend/cluster_plugin.html)与 [Operator](https://docs.alauda.io/container_platform/4.4/extend/operator.html)状态处理。已安装且健康的同版本组件复用。Ready 可直接安装。只有需另行提供且为 Absent 的扩展才用内网同名包执行 [Violet 上传](https://docs.alauda.io/container_platform/4.4/extend/upload_package.html)。状态不明时核对市场和目录，禁止按内网最新版本替代。Core 异常应检查平台安装和同步情况。
3. 按[本地存储安装](https://docs.alauda.io/container_platform/4.4/storage/storagesystem_topolvm/installation.html)核查节点 lvm2，准备 Storage Essentials 和 TopoLVM。

   1. 核对各存储节点 lvm2 和空盘，按目标补丁清单上传 Storage Essentials、TopoLVM 及基础层默认依赖 Local Storage、CSI Snapshot 安装包。等待目录可用。
   2. 在 acp-storage 按 stable、集群范围、手动审批安装 Storage Essentials。订阅必须命名为 acp-storage-operator。控制台按此名称查询，添加 -subs 会导致页面显示未安装。若发现旧名称，先核对现场并备份，禁止盲目重装或删除卷。
   3. 从 StorageFoundation/default 启用 TopoLVM，对应管理界面“存储 → 本地存储 → 开始部署”。由基础层创建订阅，不再额外创建 topolvm-operator-subs。核对组件版本、CSV 和基础层 Ready。
   4. 创建 storage.alauda.io/v1alpha1 StorageCluster，在 nativestor-system 使用 topolvm 名称，等待管理层与底层同时 Ready，禁止直接创建底层 TopolvmCluster。核对四个 Worker 的设备在线及 CSI 注册后再配置存储类、项目授权和 PVC。
   5. 交付前打开 Administrator → Storage → Local Storage，确认页面显示节点与容量且没有未安装提示。仅 CSV 成功或 PVC 已绑定不足以通过验收。
4. 按[MetalLB 文档](https://docs.alauda.io/container_platform/4.4/networking/operators/metallb_operator.html)启用 Core 插件，由插件管理 Operator 和实例，不单独上传或创建订阅。确认插件 Running、CSV Succeeded、controller 和 speaker 就绪后配置地址池及公告。按[Envoy Gateway 文档](https://docs.alauda.io/container_platform/4.4/networking/operators/envoy_gateway_operator.html)从 OperatorHub 安装平台提供的 Operator，核实订阅和 CSV，再创建 EnvoyGatewayCtl。等待 GatewayClass Accepted 后配置 Gateway 和 HTTPRoute。

5. 按[HPA 前置要求](https://docs.alauda.io/container_platform/4.4/developer/building_application/operation_maintaining/add_hpa.html)检查平台监控和资源指标 API。缺少指标服务时阻断，禁止从公网安装独立 Metrics Server。

### 默认并发流程

- 创建实例取得网卡信息后，在同一阶段预约、创建、绑定并复核 MetalLB HAVIP。绑定前两台 Worker。平台创建和 Demo 共享 runId 与 SSH 主机记录。
- Global 安装与镜像、独立包预取并行。下载只写缓存。Violet 推送使用任务锁，避免多个分支同时安装同一工具。
- 基础应用分开提交。存储、监控、网络分支并发，分支内保留顺序。先验 Storage Essentials 订阅和 StorageFoundation 再建 StorageCluster，再验控制器、四个 CSI 驱动和磁盘。已成功退出的准备 Pod 视为完成。Gateway 配置可先准备，外部访问验收等待 Web 与配置服务就绪。Job 和配置服务各自提交后立即验收。持久化在存储分支内完成，续跑仅在 StatefulSet UID、代次和 PVC、PV 身份完全一致时复用重建证据，并再次检查读写。
- 每 300 秒读取 `submissions/$id/progress.md`，报告全部应用和分支。实时资源状态与最终功能验收分开。

### 实例验收

- 复用已核对归属和有效期的预约。入口必须从用户所在网络实测。默认自动创建或复用云端 HAVIP，绑定同子网两台 Worker，限定 Speaker 范围。外部连接超时时核对绑定、宣告和路由状态。常规 HAVIP 保持 8 小时预检。仅本流程 demo-metallb 的 5 小时预约允许 3 分钟请求时间差。转为 HAVIP 后按当前账号、云端地址、子网及两个绑定端口复核，避免重复预约。仅在这两个 Worker 宣告，EnvoyProxy 的 externalTrafficPolicy 设为 Cluster，避免 Envoy Pod 不在绑定节点时无人宣告。预约失效、归属不明或返回非预期 IP 时停止，不得擅自占用地址。NodePort 仅供排障。
- 选择应用部署或持久化存储会准备 TopoLVM。检查 Worker 清单、云盘序列号、容量、分区、挂载、签名和已有 VG。只允许 Operator 在合格的 /dev/vdb 上创建卷组。禁止预建 VG、擦盘或自动替换其他默认存储类。检查 nativestor-system 的 CSI 镜像和每台 Worker 的驱动、设备状态。仅通过 project.cpaas.io/<项目名>=true 授权目标项目，先用不指定类的 PVC 做服务端 dry-run。默认类为 topolvm，采用 WaitForFirstConsumer。演示 PVC 不指定类，使用 1 GiB。验证 PVC、PV、CSI、StatefulSet 及容器内读写。当前使用节点本地盘，不提供跨节点复制。需要做持久性验收时执行 python3 demo-kit/global-demo.py "$id" persistence。仅重建受管的 acp-demo-stateful 演示 Pod，比较新旧 UID、PV 名和文件内容。
- 选择 HPA 时先复用或安装 目标补丁清单指定的 Prometheus（4.4.1 为 v4.4.10，4.4.2 为 v4.4.28）。从 `series/4.4/demo.yaml` 读取选点策略，按 `series/4.4/prometheus.yaml` 渲染。首次优先 global-worker-04，设置 preferredNode 为 Worker 名称或 IP，allowFallback 为 false 即严格指定。默认要求节点 Ready、可调度、无资源压力及阻断性污点，按可分配量扣除 Pod 资源请求后至少剩 500m CPU 和 1 GiB 内存，/cpaas/monitoring 要有 30 GiB 容量和 5 GiB 预留。允许回退时按剩余 CPU、内存、磁盘选取。保存到 dependencies/prometheus-node.json，已有落点不自动迁移。核对主 Pod 落点和 metrics.k8s.io 后再提交 HPA。确认 HPA 已获取 CPU 指标。负载触发扩缩容需另行演练。

每次执行都检查 submissions/$id/dependencies/result.json 和退出码。部署中断、缺检查项、执行异常或验收失败一律按 BLOCKED 处理。修复后用同一 runId 继续。DEPENDENCIES_VERIFIED 仅代表选定依赖已通过，仍须对照原计划核验所有容器 Demo、任务及其他选项。单阶段命令用阶段名替换 deploy，例如 verify-network 或 verify-storage。单阶段成功不能代替整体验收。


### 中断后对账

- 先查询原平台任务。恢复创建阶段时，按账号、runId、实例组和云端实例 ID、状态、网卡核对。完整组复用，缺成员或接口无响应时停止。不要清空台账重新申请。
- 预约请求丢失响应时仅采纳同账号、任务描述及网络唯一匹配的有效租约。HAVIP 已创建时核对地址与绑定，只补缺失端口。创建结果未知且无可信 ID 时保留 pending 文件并停止，先核实云端。
- Operator 重跑前重查 ProductBase、CSV、ModuleInfo 和目标版本。包 Ready 时继续安装，匹配且已安装时复用，无法判定时停止。
- Application 提交超时后回读组件、归属和声明配置。没有有效回读结果时本轮失败，禁止盲目重发。已有配置差异按容器 Skill 处理。
