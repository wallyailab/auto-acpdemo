# ACP 4.5.x 平台安装

适用范围为非 Alauda OS、x86_64、Kylin V11 的 quick-create-democluster。支持 4.5.1 和 4.5.2。CLI 根目录运行 `python3 series-plan.py 4.5.1 --check`，按[快速部署](../../../../references/quick-start.md)生成任务，版本指定 4.5.1。部署测试默认保留 default-demo.enabled 标记并准备 Demo 依赖。仅在明确只装平台时跳过这两步。保留任务目录，失败从原任务恢复。

1. 核对六机总计 48 核、96 GiB、600 GiB 和可用配额。独立仓库为第六台 4C8G，不能加入集群。五台集群节点按[节点预处理](https://docs.alauda.cn/container_platform/4.5/install/non_alauda_os/node_preprocessing.html)执行包内初始化，检查 THP、DefaultTasksMax 和 SSH。
2. Master 解开同补丁 Core，使用 res/product.yaml 默认渠道与补丁清单匹配 8 个扩展。只把匹配包放入 plugins/。版本来自 Core 的 kubernetesVersion 和 containerd 工具标签。
3. [Mirror Registry](https://docs.alauda.cn/container_platform/4.5/install/prepare/mirror-registry.html) 使用独立主机 /dev/vdb，在核对实例、容量和全盘空白后挂载 XFS 至 /cpaas/registry。安装 v3.1.4-0，HTTPS 443，随机认证，凭据保存在私有任务目录。首台 Master 还需[额外 120 GB](https://docs.alauda.cn/container_platform/4.5/install/non_alauda_os/prerequisites.html)，仓库本地存储要求至少 200 GB。每机 50+50 GiB 仅限获准的实验，不能作为生产容量依据。上传期间每 30 秒检查剩余空间，任一受监控文件系统低于 4 GiB 即中止。
4. 在 Master 执行[外部仓库上传](https://docs.alauda.cn/container_platform/4.5/install/prepare/external-platform-image-registry.html)，顺序为 all、necessary。检查仓库目录后以外部地址和凭据[启动安装器](https://docs.alauda.cn/container_platform/4.5/install/non_alauda_os/installing.html)。禁止走 Master:11443。
5. 验收安装进度、五个预期节点、系统组件、镜像来源及控制台。新增补丁需核对实际 Core、下载清单、镜像版本和仓库包，再开放预检。

## 4.5.1 日志 PoC

新建含容器的 Demo 默认并行部署[单节点 ClickHouse 日志](logging.md)。使用独立镜像仓库和 Worker 本地盘。清单中的 v4.5.2 超出官方验证范围，已验证下载及离线流程，未实际部署。日志安装包仅从内网仓库下载，缺包会阻止日志推送。

## 4.5.1 容器 Demo

Global 已成功时，在原 CLI 目录加载本人的 Relay 环境变量，使用原任务 ID 补装或重试，无需再次申请主机。

```sh
python3 demo-kit/quick_demo.py deploy --run-id "$id" --version 4.5.1 --yes --background
```

默认包含 Web、ConfigMap 与 Secret、Job 与 CronJob、HPA、持久化存储。只使用本目录的 demo.yaml 和 prometheus.yaml。平台扩展从对应补丁包导入独立仓库。仅业务镜像从锁定提交下载并校验。Storage Essentials 管理四个 Worker 的存储，独立仓库盘不能作为存储节点。

从 submissions/$id/acceptance.json 读取结果和入口。记录开始时间、每次尝试与含重试的总耗时，保留 attempts/。并行分支不可累加。检查五个应用、定时任务、HPA 指标、四节点存储、PVC 读写和入口实际请求。仅 Global 成功时须明确 Demo 尚未验收。

## 4.5.1 组合部署

新场景由 scenario_policy 生成 demoModules: [container, devops]，保留 default-demo.enabled。仅需容器时设置 demoModules: [container]。只安装平台时省略标记。直接运行 quick_demo.py 仅覆盖容器。

在 CLI 目录检查组合计划，在已有成功任务上使用原任务号执行组合部署。已由任务管理器启动的组合流程只使用原任务恢复。

```sh
python3 demo-kit/modules.py plan --modules container,devops --version 4.5.1
python3 demo-kit/modules.py deploy --modules container,devops --version 4.5.1 --run-id "$id" --yes
python3 deployment-job/deployment_job_manager.py status --run-id "$id" --wait-report
```

本系列按 devops.yaml、补丁清单、Core 与现场目录选择组件。registry45.py 核对独立仓库地址和实例 ID，使用任务私有认证。容器和 DevOps 共享项目，容器负责存储。DevOps 的工作区、目录检查和扩展可独立启动，PG、Redis 等存储消费者需等待 TopoLVM。已有成功容器阶段仅复核，不覆盖已有卷。

每个任务最多两个推送同时执行。安装工具单独互斥，包校验及不同工作目录可并行。通过 submissions/$id/dependencies/operations.jsonl 查看推送和排队时间，通过 module-status.json 查看依赖和执行状态。--wait-report 约两秒扫描本地状态，里程碑变化立即返回，最长五分钟常规汇报。收到 web-ready、java-acceptance 时分别交付 URL，持续跟踪整单。仅统计程序观察延迟，对话送达时间需另记。验收边界为 Java 流水线运行与页面提交号，定时、Webhook、Hub 独立触发须另行演练。

## 4.5.2 三模块部署

使用新目录和新任务号，执行快速部署流程，指定 4.5.2。默认选择 container、devops、servicemesh，关闭 loggingDeploy 和 loggingPackages。六机实验配置使用 Kylin V11。内网 acp/v4.5/intl/ 下只匹配 installer-core-v4.5.2-x86.tar，排除带其他构建后缀的文件。附件提供 138 个包名。另行使用内网 Mirror Registry v3.1.4-0，按 registry.py 的 SHA-256 校验。Core 的 product.yaml 对应本目录 4.5.2.yaml 和 demo-kit/core-4.5.2.json。

在 CLI 目录执行以下预检。

```sh
python3 series-plan.py 4.5.2 --check
python3 demo-kit/modules.py plan --modules container,devops,servicemesh --version 4.5.2
python3 demo-kit/quick_demo.py plan --version 4.5.2
PYTHONPATH=demo-kit:series/4.5 python3 -m unittest servicemesh.test_mesh test_registry test_combo45
```

与 4.4.2 相比，Multus 从 v4.4.11 更新至 v4.5.12。Sail Operator v2.2.0-r1、Kiali Operator v2.27.1-r0 保持一致。核验 kube-ovn 和 Multus 后安装 Sail。Mesh 通过 registry45.external 核验第六台机器，仅向其 HTTPS 仓库推送，集群节点检查和业务镜像准备只覆盖其余五台。执行 [Mesh 验收](../../demo-kit/servicemesh/README.md)，核对注入、默认和灰度路由、Kiali 页面和指标。
