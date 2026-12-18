# DevOps Demo

通过[模块入口](../README.md)选择 devops 或 container,devops。单选仅部署流水线需要的 Web 后端，跳过额外容器练习。workflow.py 定义依赖，demo.py 执行，详见[部署手册](runbook.md)与[流水线验收](delivery/README.md)。新调度流程仍需实机端到端验证。

适用范围为 quick-create-acp、Kylin V11、amd64、Global 单节点、workload-1 一主三工作节点。项目通过本地清单把演示需求转换为可部署资源，用真实请求、变更、恢复和报告验证演示效果。常规部署使用此处的脚本和固定 YAML。无需临时查询在线文档。Relay、ACP 内网包仓库、镜像源和 VPN 仍须可用。

每次 deploy、all 或独立启动流水线时，从 GitHub 重新下载并校验六个交付资源。同一次部署进入流水线时再次核对摘要，文件缺失或不匹配即停止。独立入口使用 delivery/launch.sh。workload-1 的基础 Web 后端使用 ACP 内部 Registry 的 Alpine 镜像，默认 Global 容器场景使用 GitHub 的 Nginx 和 BusyBox。

## 端到端流水线

[现场演示、运行步骤与验收说明](delivery/README.md)。默认 all 和 deploy 已包含 delivery-live。

## 从仓库根目录执行

使用当前 Mac 的 Python 3.9+、PyYAML、requests、SSH 和 Field CLI 依赖。默认 SSH 密钥位于 ~/.ssh/id_rsa。通过受信环境加载 CTYUN_RELAY_AK 和 CTYUN_RELAY_SK。全新创建会消耗 48 核、96 GiB 内存、约 450 GiB 云盘，只用于独立测试租户。数据盘脚本只初始化没有分区、挂载和文件系统签名的 /dev/vdb。脚本不会释放旧环境。

```bash
kit=skill/field-acp-deploy/tools/acp-deploy-cli/demo-kit/devops
"$kit/run.sh" all
```

all 自动分配运行 ID，先从 GitHub 下载并校验资源，再创建并等待 ACP，准备磁盘和镜像，安装扩展，启动应用，写入样例，推送 Harbor，扫描代码，验证服务并演练容器。记下第一行的运行 ID。已创建过的任务用下方分步命令。重复执行 all 会申请新环境。

| 操作 | 命令 |
|---|---|
| 仅创建平台 | `"$kit/run.sh" create` |
| 从已完成的本地任务读取节点，离线渲染 | `"$kit/run.sh" render "$run"` |
| 已有平台，继续全部 Demo | `"$kit/run.sh" deploy "$run"` |
| 指定本次独占、已预约的 MetalLB 地址 | `"$kit/run.sh" deploy "$run" --vip "$vip"` |
| 只检查应用和上次流水线 | `"$kit/run.sh" health "$run"` |
| 再次做真实容器演练 | `"$kit/run.sh" verify "$run"` |
| 只跑集群内代码扫描 | `"$kit/run.sh" scan "$run"` |
| 回收后的恢复检查 | `"$kit/run.sh" recover "$run"` |

可单独调用 prepare、extensions、apps、seed、push。prepare 准备磁盘和扫描插件，extensions 安装数据服务、数据库 Operator、NFS、MetalLB、Envoy Gateway 和五个 DevOps Operator。apps 部署项目与命名空间、四个静态卷、容器应用、数据库和中间件。seed 写入 GitLab、Nexus、SonarQube、Harbor 样例并应用固定名称流水线。push 推送并回读示例层。扫描采用临时 Pod 和短期项目令牌，结束时撤销令牌和删除 Pod。local_scan 为本地 Java 备用入口，需要 JAVA_HOME。verify 会重建演示 Pod、扩缩容和回滚，通常需等 HPA 稳定窗口结束。不要在客户正在操作时执行。

## 部署后的访问说明

apps 和 verify 会打印并更新 container-access.md。delivery 在 PipelineRun 和发布页面验证通过后打印并更新 devops-access.md。两份文件位于 work/replay-运行ID，均可直接用于[用户反馈](../../../../references/demo-handoff.md)。all 与 deploy 包含发布和容器验收。仅以本次成功阶段的输出为准。

## 重跑与资源下载

- 默认从 global-orchestrator/jobs 下的本次台账读取节点。渲染和证据输出在仓库 work/replay-运行ID。已验证脚本读取本次真实拓扑，也测试了替换 IP、拒绝错误版本和地址冲突。
- GitHub 4.4.2 分支提供 5 个完整镜像与 3 个配套文件。每次从固定提交重新下载所需文件并核对 SHA256，下载失败时停止。CI 镜像内置 Linux crane 和 Coverage。部署机另有 Intel Mac crane。
- 不提供 VIP 时不分配地址池。访问说明读取 Web Service 实际分配的 NodePort。Gateway 的端口由集群分配，使用 `kubectl -n envoy-gateway-operator get svc` 确认。云网络可能不转发 L2 地址。本次地址仅适用于本次环境。
- 8 小时只用于预估。all 或 deploy 失败且 Relay 凭据存在时，尝试恢复检查。只有台账的 5 台机器全部匹配本账号，且两次间隔 45 秒的 Relay 查询均确认消失，才以新 ID 重建一次。部分消失、网络中断或查询失败均停下。不会回收任何机器，不会在任务完成后持续续租。恢复不继承旧 VIP 或临时业务数据。
- 已验证现有环境的渲染、样例、集群内扫描、服务检查和容器复测。尚未额外购买第二套空白机器验证整条 all 或实际过期恢复。若新环境的镜像目录、软件源、配额或准入设置变化，优先查看该阶段输出和 Field 的 job-state.json。不要复用其他版本包。
- 仅限受信测试网络。各应用 NodePort 使用 HTTP，ACP 使用测试证书。账号从平台授权的 Secret 查看，不要将本地凭据、work 或部署任务目录打包给客户。

## 已知问题与已固化修复

| 现象 | 本地处理 |
|---|---|
| 项目没有动态存储类使用权限 | 为演示实例预绑定独立 NFS 静态 PV，Retain 策略，启用 root_squash。动态存储授权仍需平台管理员分配 |
| Harbor 初始化改权限失败，核心服务连不上数据库 | NFS 目录属主 10000，显式映射数据库和 Redis Secret 的 password 键 |
| GitLab 迁移时 PostgreSQL 共享内存不足 | PostgreSQL 16，max_locks_per_transaction 设为 512，数据库使用独立数据目录 |
| SonarQube 正常启动却没有质量配置 | 安装固定版 Python 插件，执行真实分析并等待质量门禁。仅覆盖 Python 样例 |
| Nexus 制品空文件 | 以 application/octet-stream 上传，并按字节回读 |
| Tekton 跨 Pod 读取不到 emptyDir 文件 | 通过 Task Result 传递版本，下载 Nexus 制品核对并请求 Web 健康接口 |
| 老 Pod 事件过期 | 先滚动更新可观测性样例，再读取新 Pod 事件 |
| CLI 未实现两个行为验收器 | 另用 exercise.py 做持久化与 HPA 演练，保留原始报告，仅补齐相应 BLOCKED 项 |

本套件未配置 GitLab 对象存储、Harbor Trivy 或生产高可用。基础流水线用于版本核对。完整交付使用 [delivery-live](delivery/README.md)，从 GitLab 自动触发到网页版本验证。

## 数据服务

完整 DevOps 才需要数据库。依次在 Global 安装 application-services-core，在 workload-1 按推荐命名空间安装 rds-operator、postgres-operator、redis-operator，使用 stable 渠道和 4.4.2 下载清单。仅在演示 PostgreSQL 管理界面时按文档启用 Alpha 的 middleware-rds-postgresql 功能开关。

脚本创建一个单实例 PG 16，分配三个独立数据库和用户。GitLab 和 Harbor 各用一个 Redis 7.2 Sentinel 实例，RDB 持久化 2Gi。优先使用唯一默认存储类，独立 DevOps 环境未配置默认类时使用该场景创建的 acp-demo-nfs。确认状态和关联 Secret 后再部署应用。缺少凭据时停止，禁止补拉公网 PG、Redis 或复用旧库密码。此路径需新集群联调，已有裸 Deployment 环境需另行规划迁移。

参考 [GitLab](https://docs.alauda.io/alauda-build-of-gitlab/18.8/install/02_gitlab_credential.html)、[Harbor](https://docs.alauda.io/alauda-build-of-harbor/2.14/install/02_harbor_credential.html)、[PostgreSQL](https://docs.alauda.io/postgresql/4.3/installation.html) 和 [Redis](https://docs.alauda.io/redis/5.1/installation.html)。
