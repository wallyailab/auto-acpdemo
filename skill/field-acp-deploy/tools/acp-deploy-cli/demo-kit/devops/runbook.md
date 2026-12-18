# ACP 4.4 DevOps 操作说明

先检查[系列和补丁](../../series/README.md)。4.4.2 使用[本地套件](README.md)。其他补丁先核对本次清单、依赖和 CR 示例，不能复用固定包名。按序推送 Operator，确认 InstallPlan、CSV、Pod、应用 Running、迁移任务及真实操作。

| 应用 | 4.4.2 已验证配置 | 验收 |
|---|---|---|
| GitLab | PostgreSQL 16，独立 Redis，max_locks_per_transaction 为 512，迁移后串行初始化仓库和读取身份 | 私有仓库提交和流水线检出同一完整 SHA |
| SonarQube | 独立数据库，安装 Python 分析插件，使用集群内 Java 扫描器 | 确认语言和质量配置存在，导入真实测试覆盖率，门禁失败停止发布 |
| Nexus | maven-releases，二进制上传，版本与短提交号共同定位 | 重新下载并校验 SHA-256，镜像使用回读制品 |
| Harbor | 显式指定数据库和 Redis Secret 键，静态 NFS 目录 UID/GID 为 10000 | 项目级推拉身份分离，远端摘要与实际部署一致 |
| Tekton | delivery-live。每分钟轮询默认分支最新提交，以提交号去重 | build、rollout、verify 均成功，页面与 /version 对应新提交 |

[完整发布流程](delivery/README.md) 包含演示步骤和重试命令。acp-demo-delivery 只核对制品和连通性。每次验收保存 PipelineRun、提交号、质量结果、制品位置、镜像摘要、页面版本与访问路径。新增版本应保留上次成功证据。

初始化仅适用于受信临时内网。不得把测试环境的 HTTP 配置、演示凭据或单节点存储作为生产默认值。
