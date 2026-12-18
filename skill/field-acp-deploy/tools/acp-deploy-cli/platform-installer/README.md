# platform-installer

`platform-installer` 用于通过 ACP 安装包内的 kind installer 服务创建 Global 平台。

它不是 Kubernetes CRD，也不是 `kubectl apply` 资源。执行流程是：

1. 读取 YAML 部署参数；
2. 生成 installer API 所需的配置 JSON；
3. 调用 installer 服务：
   - `POST /api/config`
   - `GET /api/progress`

## 运行前准备

需要先在 Agent 机器上启动 installer 服务：

```bash
cd /root/installer && bash setup.sh
```

确认接口可访问：

```text
http://<installer-ip>:8080/api/config
http://<installer-ip>:8080/api/progress
```

## 运行

从 `tools/acp-deploy-cli/` 目录执行 dry-run：

```bash
python3 platform-installer/platform_install.py \
  --values platform-installer/values/platform-install-values.template.yaml \
  --dry-run
```

真实提交 installer API 时必须显式传入 `--yes`，且不要加 `--dry-run`。在 skill 全流程中由 `global-orchestrator --step all --yes` 统一触发，通常不要直接运行底层命令：

```bash
python3 platform-installer/platform_install.py \
  --values platform-installer/values/values-<runId>.yaml \
  --state-file platform-installer/state/<runId>-state.json \
  --result-file platform-installer/state/<runId>-result.json \
  --wait-timeout 0 \
  --yes
```

## 关键参数

| 字段 | 说明 |
|---|---|
| `installer.ip` / `installer.endpoint` | installer API 地址 |
| `admin.*` | ACP admin 用户和密码；输出时必须脱敏 |
| `registry.*` | 镜像仓库信息 |
| `version.kubernetes` / `version.cri` | 可填写具体版本或 `latest`；`latest` 会从 installer registry tags 解析，并按 `version.latest*Seconds` 等待 tags 稳定 |
| `vip.address` / `vip.ip` | Global VIP 地址；无论是否启用自建 VIP 都会写入 installer config。单 master 可留空自动使用 master IP，多 master 必须显式配置，或明确使用 `console.clusterHA` 作为 VIP |
| `console.clusterHA` | Global HA 地址；为空时默认使用最终 VIP 地址，不能包含端口 |
| `console.platformDomain` | 平台访问地址 |
| `nodes.controlPlanes` / `nodes.workers` | 节点清单和 SSH 认证 |
| `installerConfig.product[]` | 可选的 installer 顶层产品列表；必须包含 `base` 和 `acp`。ACP 4.0/4.1/4.2 profile 固定生成 `[base, acp]`，避免 Global 初装默认带入 ASM 和 Data Services |
| `installerConfig.elasticSearch.*` | 可选的 installer 顶层 Elasticsearch 开关；所有 ACP profile 默认生成 `runOnMaster: false`、`isUseDefault: false`，使 kind installer 默认不安装内置 Elasticsearch |
| `extraPlugins` | installer 额外 ModulePlugin 配置；禁止包含 `elasticSearch`，关闭内置 Elasticsearch 只能使用 `installerConfig.elasticSearch` |

## 状态与结果

| CLI 参数 | 说明 |
|---|---|
| `--state-file` | 写入阶段状态、错误和最后一次 `/api/progress` |
| `--result-file` | 写入机器可读 RESULT_JSON |
| `--timeout` | 单次 installer HTTP/API 请求超时，不是总等待超时 |
| `--poll-interval` | `/api/progress` 轮询间隔 |
| `--progress-interval` | 安装等待心跳输出间隔；状态变化时立即输出 |
| `--stagnant-warning-seconds` | `/api/progress` 长时间无变化的告警阈值；只告警并继续心跳 |
| `--wait-timeout` | 等待 `/api/progress` 的总超时时间；`0` 表示不限制 |

等待 Global 安装时不要依赖外层长超时；工具会周期查询 `/api/progress`，以顶层 `status == Success` 作为完成条件，只输出心跳摘要，把完整最后观测写入 state。失败或卡住时先读取 state 中的 `lastError`、`stages.postConfig`、`stages.waitProgress.lastProgress`、`stages.waitProgress.analysis`，不要立即重复 POST `/api/config`。安装完成后的默认 verify 不再把 Kubernetes Pod JSON 等诊断作为硬门禁。

## 验证提醒

不要只根据 `/api/progress` message 中出现的 `Success` 判断完成，必须解析顶层 JSON `status`。默认 Global verify 只以顶层 `status == Success` 作为完成门槛；Kubernetes 节点、Pod、`clustermodule/global` 和 Console HTTPS 仅在显式启用 `verify.kubernetesChecks: true` 时作为附加诊断。
