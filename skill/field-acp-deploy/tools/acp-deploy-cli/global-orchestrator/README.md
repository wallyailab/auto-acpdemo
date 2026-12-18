# global-orchestrator

`global-orchestrator` 是 ACP Global 自动化创建的上层编排器。它读取一个总 values，校验 instance state，生成下游 values，按阶段调用 `node-initializer` 与 `platform-installer`，并可在 Global 节点安装/登录 ACP CLI `ac`、生成 API 自动化测试用平台 token。

第一版不自动创建或释放云主机；云主机生命周期由 `instance-manager` 管理。

新建 ACP 的首个 Kubernetes / Global 集群名称固定为 `global`。编排器会把 `cluster.type=global` 的 `cluster.name` 规范化为 `global`。

## 运行位置

从 `tools/acp-deploy-cli/` 目录运行：

```bash
python3 global-orchestrator/global_orchestrator.py --help
```

## 目录

```text
global-orchestrator/
├── README.md
├── global_orchestrator.py
└── values/
    ├── global-orchestrator-values.template.yaml
    ├── global-orchestrator-values.example.yaml
    └── quick-global-values.template.yaml
```

运行后会按 values 中的 `paths.*` 生成：

```text
node-initializer/values/generated-*.yaml
platform-installer/values/generated-*.yaml
global-orchestrator/state/*-state.json
global-orchestrator/state/*-access.txt
global-orchestrator/state/<runId>-platform-token.env
global-orchestrator/state/node-init-state.json
global-orchestrator/state/platform-install-state.json
global-orchestrator/state/*-result.json
```

## 最少需要提供的信息

| 信息 | YAML 字段 | 说明 |
|---|---|---|
| 实例状态台账 | `paths.instanceStateFile` | 只读校验机器是否存在且 running |
| kind/installer/Agent 机器 | `installerHost.*` | 用于下载安装包、解压、获取 `init.sh`、启动 kind installer |
| SSH 认证 | `ssh.*` | 默认使用 `~/.ssh/id_rsa` / `~/.ssh/id_rsa.pub`，plan 阶段校验文件存在并尽量校验公私钥匹配 |
| Global 节点 | `global.nodes.controlPlanes`、`global.nodes.workers` | 用于生成 installer 配置 |
| 节点初始化策略 | `nodeInit` | 用于生成 node-initializer values |
| ACP 安装参数 | `global.admin`、`global.console`、`global.version`、`global.network` | 用于生成 platform-installer values；`global.version` 的 Kubernetes/CRI 仓库字段由 ACP 系列 profile 按完整版本注入，显式值可覆盖 |
| ACP CLI | `acCli.*` | 用于安装 `/usr/bin/ac`、登录默认 `apitest` session，并生成 API 自动化测试用 `ACP_PLATFORM_TOKEN` env 文件 |

## 安全门禁

没有 `--yes` 时：

- 不会向 `node_init.py` 传 `--yes`；
- 不会真实执行 `init.sh --update-cmdline`；
- 不会 SSH 到 Agent 下载 installer/core 包、安装 violet 或安装 ACP CLI `ac`；
- 不会触发节点重启；
- 不会执行 Agent 机器上的 `installer` 目录下的 `setup.sh`；
- 调用 `platform_install.py` 时一定加 `--dry-run`；
- 不会 POST `/api/config`；
- 不会执行 `ac login` 或创建长期平台 token。

真实执行必须显式传 `--yes`，并会向 `platform_install.py` 透传 `--yes`。

## 阶段

| step | 行为 |
|---|---|
| `plan-only` | 只读校验台账，生成下游 values，写状态文件 |
| `download-installer` | 默认在 Agent / Global kind 机器读取 ctyun ZOS 大版本目录 HTML，精确匹配 `installer-core-v<完整版本>-x86.tar` 后通过 `?download=1` 下载；显式 `downloadUrl` 时使用原 URL 下载逻辑，`violet-ac` 仅作为兼容模式 |
| `install-ac-cli` | 安装前用 `which ac` 查找并移动已有命令到远端 `/tmp/ac-cli-existing-<timestamp>-<pid>` 备份，再下载 `/usr/bin/ac` 并执行 `ac --help` 校验 |
| `init-nodes` | 调用 `node_init.py`；`--yes` 才真实初始化和重启 |
| `bootstrap-packages` | 按 `references/acp-4.4-installation.md` 校验 Core 和完整版本清单，并将 8 个 Required Aligned Extensions 下载到 `installerHost.setupDir/plugins/`；不完整则拒绝 setup |
| `setup-installer` | 8 个必需包完整后，在 `installerHost.setupDir` 下执行 `bash setup.sh` |
| `install-global` | 调用 `platform_install.py`；`--yes` 才 POST `/api/config` |
| `ac-login` | 使用默认 Console URL、`admin/本次任务生成的密码` 和 `apitest` session 登录 ACP CLI `ac` |
| `generate-platform-token` | 静默读取远端 kubeconfig token，调用 `/auth/v1/accesstoken` 创建长期 token，并只写入 0600 env 文件 |
| `install-global-extensions` | 只安装用户选择的可选扩展；新安装的必需匹配包由 bootstrap/setup 处理，不再部署后补装 |
| `configure-console` | 仅在 values 明确启用时，通过 ALB2 ConfigMap 开启静态 gzip，并先备份；保留 HTTP/2、鉴权和缓存策略 |
| `verify` | 默认检查 installer `/api/progress`、所有节点 Ready/成员 IP、ClusterModule、AppRelease、系统 Pod、Console 2xx 和 8 个必需 ModuleInfo 准确版本；installer 8080 已退出时仅接受当前 endpoint/values 对应的持久化 Complete/Success result |
| `notify-global` | `installGlobal`、必需前端和 verify 成功后发送 ACP 版本、Console 及固定默认 `admin/本次任务生成的密码` 登录凭据；必须显式 `--yes`，使用 eventKey 幂等，不会重新 POST installer 或重装扩展；其他密码仍禁止发送 |
| `all` | 按 `plan-only → download-installer → init-nodes → bootstrap-packages → setup-installer → install-global → selected extensions → configure-console → verify → notify-global` 执行；`ac` 相关阶段仅在用户显式启用时加入 |

## 快速 Global-only 模板

`values/quick-global-values.template.yaml` 用于生成 ACP 4.4 系列单节点快速 Global 配置。它固定 1 个 16C32G control-plane、workers 为空、control-plane 允许调度，并关闭场景层的 Workload、NFS、普通可选扩展和 API automation；普通可选扩展按需安装；文档要求的 8 个 Required Aligned Extensions 在 setup 前自动准备。操作系统创建参数来自 `instance-manager/image-catalog.json` 中的 Kylin V11 x86_64 公共镜像映射。

该模板中的 `<runId>` 和 `<global-master-ip>` 必须在真实执行前全部替换；master IP 要同步写入 installer host、VIP、Console 和 control-plane 节点。模板只覆盖 Global-only 流程，其当前完整版本对应的 4.4 系列 profile 按 4.3.x 结构生成，不代表完整的 Workload、扩展或 API automation 官方版本矩阵。

## 推荐执行方式

在 skill 场景下，用户已经明确要求创建/部署 ACP 且参数完整时，先执行只读 `plan-only`，再使用 Job Manager 启动脱离当前 Claude CLI/企业微信请求的后台 Worker；不要让当前请求前台等待全流程，也不要逐阶段确认：

```bash
python3 global-orchestrator/global_orchestrator.py --values global-orchestrator/values/values-<runId>.yaml --step plan-only
python3 deployment-job/deployment_job_manager.py start --values global-orchestrator/values/values-<runId>.yaml --run-id <runId> --yes

用户侧只提示：`部署状态 <runId>`；不输出 Job Manager 内部命令。
```

恢复时由 Job Manager 启动一次 `global_orchestrator.py --step all --yes --resume`；编排器按已有 state 跳过已成功/已跳过阶段，连续执行从第一个未完成阶段开始的剩余流程，不会在每个恢复阶段完成后正常退出。恢复到 `installGlobal` 时，如果没有 `postConfig.status=success`，Job Manager 只读检查 `/health`，HTTP 200 即允许新的 `/api/config` 提交；已有提交记录时仍需实时 installer `Failed` 和显式 `--retry-install-global` 门禁。若失败由 values 配置错误导致，必须把修复后的总 values 交给 Job Manager 的 `resume --retry-install-global --repair-values <file>`；Job Manager 会先执行 `plan-only` 重新生成下游 values，再更新任务快照并通过受控恢复入口提交。不要直接修改 generated values 后绕过 Job Manager 重提。只有排障或补发通知时，才单独执行某个 `--step`。

`install-global` 成功后会输出 Console URL、用户名和 `platformAccessFile` 路径；密码写入权限为 `0600` 的访问文件，实际执行建议使用 `global-orchestrator/state/<runId>-access.txt`。`generate-platform-token` 成功后只输出 token env 文件路径，实际执行建议使用 `global-orchestrator/state/<runId>-platform-token.env`，不输出 token 明文。企业微信 Global 完成通知包含集群、版本、Console 以及固定默认 `admin/本次任务生成的密码` 登录凭据；这是共享新部署环境的唯一密码例外。自定义或其他账号密码、平台 token、registry secret、完整 webhook 和本地敏感路径仍禁止发送，默认密码也不会写入通知 state/result。

分阶段恢复后如需要补发 Global 摘要，可执行：

```bash
python3 global-orchestrator/global_orchestrator.py \
  --values global-orchestrator/values/values-<runId>.yaml \
  --step notify-global \
  --yes
```

该步骤只检查当前 run 的 access 文件权限、`verify` 和必需前端阶段状态，然后外发；成功 eventKey 不会重复发送，失败或未配置机器人可安全重试。

每个阶段都会写入 orchestrator state。子工具 state/result 默认写到 orchestrator state 同目录，失败时优先读取 `lastError`、`stdoutTail`、`stderrTail`、`lastProgress` 或 `lastObservation`，不要先临时拼检查脚本。

启动 kind installer 必须进入 installer 目录执行：

```bash
cd /root/installer && bash setup.sh
```

不要写成 `bash installer/setup.sh`。
