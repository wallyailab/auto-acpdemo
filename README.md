# ACP 演示环境部署指南

连接公司 VPN 后，可以直接对 AI 说：

> 部署一套全新的 ACP 4.5.2，安装容器、DevOps 和 ServiceMesh 三套 Demo。完成后给我控制台、Web、Java 发布看板和 Kiali 拓扑链接。

## 目前支持哪些 Demo？

| Demo | 可以演示什么 | 怎么验证 |
| --- | --- | --- |
| [容器](skill/field-acp-deploy/tools/acp-deploy-cli/demo-kit/container/README.md) | 五个应用覆盖 Web 访问、ConfigMap 与 Secret、Job 与 CronJob、HPA、TopoLVM 持久化 | 通过 Gateway 打开网页并发起请求，查看定时任务和 HPA 指标，确认 Pod 重建后仍能读到原数据。 |
| [DevOps](skill/field-acp-deploy/tools/acp-deploy-cli/demo-kit/devops/README.md) | Tekton 从 GitLab 拉取 Java 示例，使用 Maven、Nexus、SonarQube 和 Harbor 完成测试、质量检查、镜像推送和发布 | 点击五个 Task 查看参数，运行时选择 `java-board-main` 模板。可在 Java 发布看板对照 Git 提交号，核对部署镜像和 Harbor 摘要。默认验收直接触发的流水线，Webhook、定时和 Hub 触发可单独验收。 |
| [ServiceMesh](skill/field-acp-deploy/tools/acp-deploy-cli/demo-kit/servicemesh/README.md) | 在 Istio 中演示 Sidecar 注入、按请求头灰度路由和 Kiali 流量拓扑 | 打开 Kiali，选择 `acp-mesh` 命名空间和最近 5 分钟，检查 `client` 到 `echo` 两个版本的流量及 HTTP 200 指标。 |

### 在 Kiali 看灰度流量

演示客户端持续发送请求，每轮先发 4 次普通请求，再发 1 次带 `x-demo: canary` 请求头的请求。普通请求应命中 `v1`，带请求头的请求应命中 `v2`。因此图上两路流量通常接近 4∶1，这个比例来自客户端的请求次数，路由依据是请求头。首次打开图表时可等待一到两个 60 秒采集周期。

## 支持版本与实测范围

本 Skill 支持 **ACP 4.4 和 4.5 两个大版本**。其中，4.4 系列已实机测试 **4.4.2**，4.5 系列已实机测试 **4.5.1 和 4.5.2**。

| 大版本 | 小版本 | 默认部署的 Demo | 实测范围 |
| --- | --- | --- | --- |
| 4.4 | 4.4.2 | 容器、DevOps、ServiceMesh | 在 5 台服务器上验证了容器应用、Java 发布和网格流量治理。 |
| 4.5 | 4.5.1 | 容器、DevOps | 验证了独立镜像仓库、容器应用和 Java 发布。 |
| 4.5 | 4.5.2 | 容器、DevOps、ServiceMesh | 在 6 台全新服务器上完成三套 Demo 验收，默认不部署日志。 |

**4.4.1 仅通过离线部署计划检查**，尚未完成整套实机验收。该版本默认部署容器、DevOps 和 ServiceMesh。

[4.5.2 部署说明](skill/field-acp-deploy/tools/acp-deploy-cli/series/4.5/README.md)记录了独立仓库和 Mesh 的安装差异。其他补丁版本请先核对 Core、扩展包清单和对应套件。

## 精简检查

本版沿用演示环境的精简检查流程。部署时按固定提交下载业务镜像，跳过部分重复的归档、摘要和磁盘检查。请使用全新的演示主机和空数据盘，勿在有业务数据的机器上运行。应用就绪、路由、存储读写和发布结果仍会验收。

## 按需部署

| 目标 | 可以直接对 AI 说 |
| --- | --- |
| 只装平台 | 部署 ACP 4.5.2，不装 Demo。 |
| 只装容器 | 部署 ACP 4.5.2，只装容器 Demo。 |
| 只装 DevOps | 部署 ACP 4.5.2，只装 DevOps Demo。 |
| 只装 ServiceMesh | 部署 ACP 4.5.2，只装 ServiceMesh Demo，返回 Kiali 流量图。 |
| 补装 | 在上次的 ACP 4.5.2 环境中补装 ServiceMesh，沿用原任务号。 |
| 继续或查进度 | 查看上次任务的进度，如果中断，从原任务恢复。 |
| 回收 | 回收本次演示的服务器、随附磁盘和专用 IP。 |

## 部署后如何访问？

保持 VPN 连接，使用部署结果中的链接。管理员密码从本机登录文件读取，切勿上传或投屏。容器应用位于 Global 集群的 `acp-demo-project` 项目、`acp-demo-workloads` 命名空间。Java 流水线位于 `acp-java`。在平台登录后打开 Kiali 的 `/clusters/global/kiali` 入口，也可以直接打开验收结果中的 `graphURL`。

## 部署前需要准备什么？

- **账号**　向公司申请天翼云（CTYUN）日工账号和个人密钥 AK、SK。请将密钥保存在本机，别发到聊天里。
- **AI 工具**　优先使用公司的 GPT 或 DeepSeek，也可以使用符合公司要求、支持自动部署的自有 AI 工具。
- **网络**　连接公司 VPN，部署期间保持电脑和网络在线。

## 个人配额与默认用量

**ACP 4.5.x 默认用满个人配额。** 4.4.x 也会用满磁盘配额，还剩 4 核和 8 GB 内存。

| 资源 | 个人配额 | 4.4.x 默认用量 | 4.5.x 默认用量 |
| --- | ---: | ---: | ---: |
| vCPU | 48 核 | 44 核 | 48 核 |
| 内存 | 96 GB | 88 GB | 96 GB |
| 磁盘 | 600 GB | 600 GB | 600 GB |

磁盘用量包括所有服务器的系统盘和数据盘。账号里已有的服务器和云盘也会占用配额。

## 默认使用多少台服务器？

| 版本 | 服务器总数 | 管理节点 | 工作节点 | 独立镜像仓库 | 每台系统盘 + 数据盘 |
| --- | ---: | --- | --- | --- | --- |
| 4.4.x | 5 台 | 1 台，12 核 24 GB | 4 台，每台 8 核 16 GB | 使用内置仓库 | 50 + 70 GB |
| 4.5.x | 6 台 | 1 台，12 核 24 GB | 4 台，每台 8 核 16 GB | 1 台，4 核 8 GB | 50 + 50 GB |

默认使用麒麟 V11。4.5.x 多出的一台服务器专门存放镜像。完整演示需要保留上表中的节点数量和磁盘布局。4.5.x 的磁盘配置低于[官方建议容量](https://docs.alauda.cn/container_platform/4.5/)，仅适合短期演示。
