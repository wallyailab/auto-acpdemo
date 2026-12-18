# Safety and State

ACP 自动部署会创建资源、修改系统配置并调用 installer API。必须优先保证可解释、可回退、可恢复。

## 授权规则

本 skill 不做逐阶段确认，采用前置参数补全 + `plan-only` + 后台 Job 模式。后台执行长任务，当前会话按 SKILL.md 的部署进度反馈规则持续跟踪。

| 场景 | 必须怎么做 |
|---|---|
| 用户明确说创建/部署/安装 ACP，且参数完整 | 视为授权执行创建云主机、生成/覆盖 values 和 `plan-only`；校验通过后通过 `deployment-job/deployment_job_manager.py start --values ... --run-id ... --yes` 启动后台 Worker。Worker 才执行下载安装包、初始化节点、准备 8 个必需匹配包、启动 installer、创建 Global 和完整验收；基础安装关闭 ac 与长期 token，只有用户显式启用依赖模式时才加入；先报告 runId，默认持续跟进至请求范围内的验收结束 |
| 用户明确说创建业务 / Workload / Region 集群，且参数完整 | 视为授权生成/覆盖 workload values、生成 manifest、执行 server dry-run、`kubectl apply`、wait 和 verify |
| 用户明确说安装集群插件 / Operator，且参数完整 | 视为授权生成/覆盖 extension values、在 Global 节点安装/使用 `violet`、必要时执行 `violet ac login/packages/download-app` 下载扩展包、执行 `violet push`、生成 manifest、执行 server dry-run、`kubectl` 或 `ac` apply、wait 和 verify |
| 用户明确说运行平台 API 自动化测试，且参数完整 | 视为授权生成/覆盖 acp-test values、从 env 或 tokenFile 读取 TOKEN、同步 Ares/测试镜像、生成 Ares env、启动测试容器、wait、verify 和 report |
| 缺少必要参数 | 一次性提示用户补齐缺失参数 |
| 参数冲突或凭据缺失 | 停止执行并提示修正 |
| 清理本地历史 output/state/values/generated 运行产物 | 先运行 `acp-cleanup/cleanup_runtime.py` dry-run 展示 allowlist 命中目标；用户明确清理后才追加 `--yes` |
| 删除/释放云主机或远端资源 | 破坏性清理操作，除非用户明确要求并再次确认，否则不要执行；云主机必须通过远端详情 `description` 的 `owner/team/by` 与当前 `team_owner` 匹配校验，本地台账仅作为可选缓存 |

不要在 values 生成/覆盖、Python 校验、或后台 Worker 内的 download-installer、install-ac-cli、init-nodes、setup-installer、install-global、ac-login、generate-platform-token 之间反复询问。后台 Job 启动后立即发送首条进度，继续使用 Job Manager 跟踪。创建业务集群时也不要在 workload values 生成/覆盖、manifest 生成、server dry-run、apply、wait、verify 之间反复询问。安装集群插件 / Operator 时也不要在 extension values 生成/覆盖、Global 节点 violet 安装、violet ac 登录/查询/下载、violet push、manifest 生成、server dry-run、apply、wait、verify 之间反复询问。运行平台 API 自动化测试时也不要在 acp-test values 生成/覆盖、TOKEN 读取、镜像同步、env 渲染、容器启动、wait、verify、report 之间反复询问。用户的创建/部署/安装/测试请求已经覆盖这些必要准备和执行阶段。

## `--yes` 规则

- 用户明确要求创建/部署/安装 ACP，且参数完整、AK/SK 可用时，当前请求只能使用 `plan-only`；随后由后台 Job Worker 执行 `--step all --yes`。
- 当前 Agent/企业微信请求禁止直接前台执行 `global_orchestrator.py --step all --yes`。
- `--yes` 覆盖下载 installer、安装 ACP CLI、节点初始化、启动 kind installer、提交 installer API、登录 `ac` 和生成 token env 文件这些创建 ACP 的必要阶段。
- 创建业务集群时，`--yes` 覆盖 workload manifest apply、wait 和 verify。
- 安装集群插件 / Operator 时，`--yes` 覆盖 Global 节点 `violet` 安装、`violet ac login/packages/download-app`、`violet push`、manifest `kubectl/ac apply`、Manual InstallPlan 自动审批、wait 和 verify。
- 运行平台 API 自动化测试时，`--yes` 覆盖 tokenFile 读取、`skopeo` 镜像同步、Ares Docker 容器启动、wait、verify 和可选 cleanup。
- 不要为每个阶段单独询问是否加 `--yes`。
- 如果用户只是询问方案、查看计划或排查，不要加 `--yes`。
- `render`、`dry-run`、`verify` 是只读或无副作用，可以不需要 `--yes`。

## 状态文件

总状态文件由 values 中的 `paths.orchestratorStateFile` 指定，例如：

```text
global-orchestrator/state/<runId>-state.json
```

状态文件应记录：

- `schemaVersion` 或 `version`；
- values 文件位置；
- instance state 文件位置；
- generated 下游 values；
- 节点校验结果；
- 每个阶段的 `pending/running/success/failed/skipped`；
- dry-run 标记、命令、return code、开始/结束时间、`stdoutTail` / `stderrTail` 和错误摘要；
- `lastError`、`lastObservation` / `lastProgress` 等最后一次观测结果，便于失败后恢复。

状态文件不要记录：

- 私钥内容；
- 明文 admin password；
- registry password / registry secret；
- 云账号 AK/SK；
- Ares env 中的平台密码、token、节点密码、第三方集成密码；
- ACP CLI 登录 token、`ACP_PLATFORM_TOKEN` 明文；
- kubeconfig 内容、证书私钥内容或 Authorization / Cookie header。

state/result 保存时应尽量脱敏并设置为 `0600`。可传路径或环境变量名，不要把 secret 原文作为参数、state 或 result 字段。

部署完成后的平台访问信息单独写入 `paths.platformAccessFile`，实际执行建议使用 `global-orchestrator/state/<runId>-access.txt`。该文件包含 Console URL、用户名和 admin password，必须保持 git 忽略。

## 恢复规则

恢复时先读 state，再读总 values：

1. 如果 `plan` 失败，修正 values 或 instance state 后重新 `plan-only`。
2. 如果 `downloadInstaller` 失败，检查 Agent 到 ctyun 仓库的网络、`acp/v<major>.<minor>/` listing、完整小版本 x86 文件名和目标路径权限；若显式使用 `violet-ac`，再检查 violet 登录。
3. 如果 `installAcCli` 失败，检查 Agent 网络、`ac` 下载 URL、`/usr/bin/ac` 权限和 `ac --help` 输出。
4. 如果 `initNodes` 中断，先确认节点是否已经重启并恢复 SSH，再按目标 IP 单独重试。
5. 如果 `setupInstaller` 失败，SSH 到 Agent 检查 `/root/installer` 和 setup 输出。
6. 如果 `installGlobal` 失败，先查 installer `/api/progress` 和 installer 日志。普通 `resume` 会让编排器按已有 state 跳过已完成阶段并连续执行剩余阶段。若 `platform-install-state.json` 没有 `postConfig.status=success`，Job Manager 只读检查 installer `/health`，HTTP 200 即允许提交新的 `/api/config`；若已有 `postConfig.status=success`，则必须使用 `resume --retry-install-global`，并要求实时 `/api/progress` 明确为 `Failed`，避免重复提交。该检查只读，不修改或覆盖运行 values；健康检查非 200、网络探测失败、状态仍在运行或已有提交但未 Failed 时继续拒绝。
7. 如果 `acLogin` 失败，检查 Console URL、默认 admin 密码和 `/usr/bin/ac` 是否可执行；不要在日志中回显密码。
8. 如果 `generatePlatformToken` 失败，检查远端 `/root/.kube/config` 是否已有 token，以及 `/auth/v1/accesstoken` 是否可访问；不要打印 kubeconfig 或 token 明文。
9. 如果能力计划中的 `installGlobalExtensions` 失败，先看 ProductBase artifact 判定和 cluster-extensions state；已存在项不要重装，未知状态先排查 schema/channel，只有 `Absent` 项可进入补装。未请求扩展时该阶段应为 skipped，不得把它当作 Global 核心失败。
10. 如果 `verify` 一直 running，用 `acp-verify/acp_verify.py` 或 Kubernetes 只读检查判断真实状态，不要临时拼检查脚本。installer 8080 已退出时，持久化成功结果必须和当前 endpoint、generated values 匹配，且不能覆盖实时 `Failed`。
11. 如果 Global 通知未发送，在 verify 和必需前端阶段成功后执行 `--step notify-global --yes`；该步骤使用 eventKey 幂等，不重新 POST `/api/config`。未配置 webhook 或发送失败不改变部署成功状态。
12. 如果 `workload-cluster` 的 `wait` 超时，先看 workload state 中的 `lastObservation.resources`，确认 CAPI / UserProvisionedCluster / machine pool 哪个资源未 Ready。

## Secrets 处理

- 云 API AK/SK 只从环境变量读取。
- SSH 默认配置 `keyFile=~/.ssh/id_rsa` 和 `publicKeyFile=~/.ssh/id_rsa.pub`；创建云主机时把 `publicKeyFile` 传给 `instance-manager --ssh-public-key`。
- 不自动生成 SSH key pair；默认 key 不存在时提示用户先生成或指定已有 key，不要让用户粘贴私钥内容。
- 输出命令时隐藏密码参数和值。
- values 可以包含密码字段；部署完成后把平台访问信息写入 `paths.platformAccessFile`，终端输出文件路径，不直接刷明文密码。ACP CLI 登录默认使用 `global.admin`，命令、state 和结果必须脱敏 `AC_LOGIN_PASSWORD`。
- 安装集群插件 / Operator 时，AC token、平台 token、平台密码、registry 密码只通过环境变量传入；values 只保存 env var 名，精确 `packagePath` 不可用且显式允许 Marketplace 回退时才使用 `violet.ac.*` 下载扩展包。
- 创建业务集群时，目标 registry 凭据默认实时读取当前 Global 的 `cpaas-system/registry-admin` Secret；values 只保存 Secret 定位信息，不保存明文密码，也不把某套 ACP 的 registry 密码复用到其它环境。
- 运行平台 API 自动化测试时，镜像同步默认在 Global master 上执行 `skopeo`，目标平台 `11443` registry 默认需要认证，优先通过 Global 节点 ACP CLI 切换到 `global` 后读取当前 Global 的 `cpaas-system/registry-admin` Secret，不依赖 kubectl 当前上下文；只有目标 registry 明确无需认证时，才设置 `noAuth: true`。
- 运行平台 API 自动化测试时，源 registry TLS 配置、平台密码、token、节点密码只通过 values/env 控制；不要默认追加 `--src-tls-verify=false`，只有源仓库 x509 证书错误时才显式设置 `registry.source.tlsVerify=false`。完整 Ares env 只写入 git 忽略的 `acp-test/output/`，终端默认只输出脱敏 env。
- 不把 kubeconfig 内容写入 values、manifest、state 或回复；只保存 kubeconfig 路径。生成长期 token 时只能静默读取远端 kubeconfig 中的 token，并立即加入脱敏 secrets。
- `ACP_PLATFORM_TOKEN` 只写入 git 忽略的 0600 env 文件；API 自动化测试通过 `platform.tokenFile` 读取时，不打印文件内容。
- `cluster-extensions` 完整 manifest 和 state 写入 git 忽略目录，终端默认只输出脱敏信息。`acp-test` 的 output/state/result 同样必须保持 git 忽略。
- Global 通知可能包含默认登录凭据。发送前检查通知配置和内容，未授权或含明文密码时禁用外发。

## 本地运行产物清理

`acp-cleanup/cleanup_runtime.py` 只处理本地 allowlist 中的 git-ignored runtime 文件，例如 output/state/values/generated/result/access/token/env。默认 dry-run，只展示路径和类型，不读取或打印文件内容；用户明确要求清理后才追加 `--yes`。清理工具不得释放云主机、不得删除远端容器、不得删除 `*.template.yaml`、`*.example.yaml`、profile、catalog、reference 或源码文件。

## 旧机器和 TTL

不要复用已到 TTL、已 release、或状态不明的机器。`instance-manager/instances-state.json` 中不是 running/running 的记录应视为不可用。
