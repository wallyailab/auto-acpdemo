# Java 发布看板 · ACP 4.4.1 / 4.4.2 / 4.5.1 / 4.5.2

在已验收的 1 管理节点、4 工作节点 Global 上演示。现有容器 Demo 保持独立，使用 acp-java 命名空间。仅在隔离实验网络使用 HTTP NodePort。请勿把内部服务直接暴露到公网。

## 并行部署

4.5.x 按 [独立流程](../../series/4.5/README.md) 核验外部仓库。以下 MinIO 说明仅适用于 4.4.x。先核对任务台账、SSH、平台凭据及内网安装包目录。4.4 标准新建任务复用平台挂载结果。只在专用实验集群使用。工具镜像来自补丁清单中的安装包，Java 分析器由 Nexus 代理获取并核对 SHA256。需允许 Nexus 访问 Maven Central。

- 组合选择由容器分支管理 TopoLVM、HAVIP 和 Gateway。DevOps 分支只等存储就绪，不等容器应用验收。单选 DevOps 时可复用已有 TopoLVM 或调用共享存储安装步骤，不申请 HAVIP。
- 先核对实际版本和平台目录。独立扩展仅在 Absent 时准备安装包，每次最多暂存两个包，在最后一台 Worker 临时下载并用 Violet 检查，上传与容器共享任务级并发上限。已安装且版本匹配的组件复用，状态不明或版本冲突时停止该分支。
- PostgreSQL 和两组 Redis 在各自依赖满足后并行创建。Nexus 无数据库依赖，SonarQube 使用 PostgreSQL，GitLab 和 Harbor 分别等待 PostgreSQL 与各自的 Redis。Java 分析器等待 Nexus、SonarQube。五个连接器分别等待对应服务，全部就绪后发布应用。Hub 目录同步可与应用发布重叠。
- 调度器最多同时运行六个顶层任务。按节点 CPU 或内存申请占比的最高值限制新增扩展、数据库和工具实例任务，低于 85% 时最多四个，85% 至不足 95% 时两个，达到 95% 或读取失败时一个。调度时最多每 45 秒重新采样一次。容器分支有自己的内部并发控制。
- 在 submissions 下按任务号查看 module-status.json。容器验收通过立即提供其 URL，Java 版本匹配后提供独立 URL。某分支失败时只阻断相关下游。任务管理器中的组合任务从 deploy-demo 恢复，独立部署重新执行原命令。重新核对集群现状、服务和凭据，已验收且提交号一致的 Java 页面可复用。定时、推送与 Hub 触发的完整演练单独验收。

## 自动恢复与耗时

- 管理节点全盘空盘检查和安装器 plugins 目录准备并行。两项都成功后才允许 setup。任一失败，保留各自的状态记录并停止安装。
- 平台目录仅有旧版本时，只允许补丁清单唯一匹配的独立包进入 Violet 校验。已安装版本冲突、来源不明或 Core 缺件时停止。订阅在目录同步后重新检查，安装计划必须与目标 CSV 一致。
- 调度器在原任务内对清单读取、扩展就绪检查及已记录 BLOCKED 的容器任务各允许一次恢复。扩展恢复只接受已安装的目标版本。记录 firstFailure，恢复未通过时继续阻断下游。禁止手工修改成功状态或无条件重复推包、下单及触发流水线。
- 汇总以任务起止时间为准，重叠时段计一次，保留部署重试，仅扣除已确认的外部中断。

## 演示

在 acp-deploy-cli 下执行 python3 demo-kit/modules.py deploy --version "$version" --modules devops --run-id "$run" --yes。脚本为实验用 Harbor 配置独立的 containerd hosts.toml，创建私有仓库及最小范围的运行凭据。GitLab 实例允许向指定 EventListener 域名发送请求。未启用制品对象存储的演示实例关闭 CI 增量日志。首次部署会创建 root/java-board，已存在时保留远端源码。

1. 在 GitLab 修改 Board.java 中的 VERSION 并提交到 main。GitLab 通过带密钥的 Webhook 触发 Tekton，只接收本项目 main 的推送。自动验收通过 GitLab 的 `/test/push_events` 触发，随后核对 PipelineRun 和实际检出的提交。
2. 在 acp-java 的 java-board 流水线检查 checkout、test-package、quality-gate、build-publish、rollout。Nexus 的 maven-public 代理依赖。SonarQube 项目 java-board 的质量门禁失败会阻断发布。
3. 在 Harbor 的 java-board/app 中查看完整提交号标签。Deployment 使用镜像摘要。用 NodePort 30085 的 /version 与 GitLab 对照，打开首页点击请求按钮。
4. 需要定时演示时，手动从暂停的 java-schedule 创建一次 Job。默认不周期运行。手工触发可用 pipeline.py 生成的 PipelineRun。
5. Kubernetes 发布令牌申请时长为 24 小时，实际时长由集群决定。过期后重新执行入口刷新。GitLab 与 Harbor 机器人有效期 30 天，需要轮换。不要将 Secret、站点配置或集群导出的 YAML 加入 Git。

[流水线教程](https://docs.alauda.cn/alauda-devops-pipelines/4.15/pipelines/tutorials/application-cicd-ci.html) · [连接器](https://docs.alauda.cn/alauda-devops-connectors/1.15/connectors/quick_start.html)

## 自定义目录验收

在已安装 Artifact Hub Shim 1.0 的管理节点上，从 devops 目录运行下列命令。各参数依次为平台镜像仓库、带协议的 GitLab 地址、Harbor 主机与端口、流水线工作节点名。需要 Python requests、PyYAML 和已授权的 kubectl。先确认 java-board、五个 Connector、maven-cache 均已准备好。

```sh
python3 publish_catalog.py "$registry" "$gitlab" "$harbor" "$worker"
kubectl -n artifacthub-shim-system describe configmap java-catalog
```

首次创建私有 root/java-catalog 和只读令牌。重新部署时比对 Git 提交和每个文件的 SHA256。只更新有本任务托管记录且未发生外部变更的文件。无托管证据的旧目录或用户修改过的文件保留并报告冲突。两个 RepositorySourceReady 事件分别对应 java-tasks 和 java-pipelines。将脚本输出的最后一行 JSON 保存为 hubrun.json，在两个来源就绪后用 kubectl create -f hubrun.json 验证。PipelineRun 从 java-pipelines 获取 java-board，后者从 java-tasks 获取五个独立的 java-* Task，版本均为 1.0。目录仅向 acp-java 开放。30 天内轮换目录只读凭据。

[Artifact Hub Shim 私有 Git 目录配置](https://docs.alauda.io/alauda-devops-artifacthub-shim/1.0/how_to/configure_custom_git_repositories.html)

## 验收与恢复

默认 basic 验收核对实际提交号、镜像摘要及页面版本。新场景选择 devopsAcceptance: full 或在已有任务的模块命令添加 --full-acceptance，可增加 GitLab 测试推送、从暂停的 CronJob 模板启动单次作业、Hub 解析运行三项。额外验收串行，避免同时写同一个应用。测试事件不修改源码，单次作业不验证定时器到点调度。

在任务目录查看 verification.json。NOT_RUN 表示没有执行，只有 PASS 代表验收通过。builds 保存创建意图及 PipelineRun 名称、UID。恢复时先核对原构建。明确失败且重试时才使用新实例，触发结果不明时请核对事件和任务，禁止盲目重复发送。catalog-proof.json 保存核对过的 Git 提交、文件摘要及目录配置版本。已有目录与模板冲突时先核对 Git 差异，勿强制覆盖。

两系列共用批次标识。进度只采用本批次的回执，旧构建须重新核对。网络失败时若存储仍可用，Java 可以继续；存储安装终止且现场未就绪时，数据库分支停止等待。

## ACP 4.4 和 4.5 的 Java 流水线

在 acp-java 的流水线中打开 java-board，选择「操作 → 更新 → 任务编排」，点击节点查看参数和工作区。只查看时点取消。4.5.2 的详情页若只读表单为空，可切换到 YAML 查看绑定。旧执行记录仍保留原来的步骤。

七个流水线参数为 git-url、git-revision、image、sonar-project-key、namespace、deployment 和 container。五个命名空间 Task 依次执行，使用 Demo 专用实现和连接器 CSI 工作区。它们与手册的流程对应，参数名和内置 Hub 模板可能不同。

| 节点 | Task 参数 |
| --- | --- |
| git-clone | url、revision |
| maven | goals、pom |
| sonarqube | sonar-project-key、revision、sources、java-binaries、quality-gate-wait |
| buildah | image、revision、context、dockerfile、tls-verify |
| kubectl | namespace、deployment、container、image、timeout |

每次执行创建独立的 source PVC，五个任务在同一节点共享源码。Maven 单独使用 maven-cache。专用演示集群按手册关闭 Tekton coschedule，这个设置影响整个集群。清理旧 PipelineRun 时一并回收其源码卷。单独执行目录中的 TaskRun 示例前需按实际情况提供已有源码工作区、提交号和镜像摘要。

## 手动运行模板 java-board-main

打开 acp-java → Pipelines → java-board → Run，在 Run Templates 下点击 java-board-main，确认提示应用成功后点击 Run。也可以在 Run Template 列表中打开模板再点 Run。默认构建 main 当前提交。如需复现旧版本，把 git-revision 改为原执行的完整提交号。

模板带入七个参数和七个工作区。五个任务分别通过 taskRunSpecs 绑定 java-ci 和 Maven 缓存所在节点，避免从 Run 弹窗选模板时丢失全局配置。已有同名模板会保留，部署不会自动触发模板。

### Task 详情页兼容处理

4.4 和 4.5 的 DevOps 部署完成后，脚本逐个检查本次集群的 frontend 副本。仅对已验证的流水线前端文件补充详情页缺失的 Angular 服务，写入前后均校验 SHA256。当前实测版本为 ACP 4.5.2 的 pipeline-v2-frontend v4.15.0-g9437503。同一控制台的所有用户都会看到变更。未匹配版本跳过，不改镜像或工作负载定义。

在 submissions 下的任务目录查看 task-preview.json。patched 表示已应用，no-match 或 unsupported 表示未修改。控制台 Pod 重建会重置临时缓存。在原任务的 SSH 环境下，从 acp-deploy-cli 目录执行以下命令，按需将 check 换成 apply 或 rollback。

```sh
python3 demo-kit/devops/preview.py "$RUN_ID" check
```
