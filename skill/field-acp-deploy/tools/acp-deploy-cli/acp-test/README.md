# acp-test

`acp-test` 用于把 ACP 4.3.1 API 自动化测试流程沉淀为可重复执行的工具：同步必选 Ares 镜像及按测试范围启用的测试镜像、生成 Ares env、启动测试容器，并查询状态、日志和报告。

## 快速开始

从 `tools/acp-deploy-cli/` 目录执行：

```bash
cp acp-test/values/acp-test-values.template.yaml acp-test/values/values-<runId>.yaml
```

`acp-test-values.example.yaml` 只用于参考一组具体填写方式，不直接作为运行文件。

按现场环境修改：

- `platform.url`
- `test.regionName`
- `nodeAccess.vmIps`
- `registry.destination.address`
- `images.items[].destination`
- `runner.image`
- 如当前 agent 机器没有 Docker，配置 `runner.remote.enabled=true`，在 Global 节点使用 `nerdctl` 或 `docker` 运行 Ares
- `output.*`

镜像同步默认通过 SSH 在 Global master 上执行 `skopeo copy`，从无需认证的 `mirror.invalid` 拉取后直接推送到当前平台 `11443` 仓库。Global registry 默认需要认证，优先在 Global 节点用 ACP CLI 切回 `global` 集群后读取当前 Global 的 `cpaas-system/registry-admin` Secret，避免 kubeconfig 当前上下文停留在业务集群导致读取失败：

```yaml
registry:
  destination:
    address: 192.0.2.10:11443
    noAuth: false
    fromGlobalSecret:
      enabled: true
      backend: ac
      acBinary: /usr/bin/ac
      acSession: apitest
      acCluster: global
  source:
    registry: mirror.invalid
    useCredentialsIfPresent: false
```

只有目标 registry 明确无需认证时，才设置 `registry.destination.noAuth=true`。

准备平台认证：

```bash
export ACP_PLATFORM_USERNAME='平台管理员用户名'
export ACP_PLATFORM_PASSWORD='平台管理员密码'
# 可选：如果已在当前 shell 导入 token，优先读取该变量
export ACP_PLATFORM_TOKEN='平台 access token'
```

Ares 的 `TOKEN` 必填。读取优先级为：`platform.tokenEnv`（如 `ACP_PLATFORM_TOKEN`）→ `platform.tokenFile`（如 Global 编排器生成的 `global-orchestrator/state/<runId>-platform-token.env`）→ `platform.tokenGenerate`。如果只有界面登录态的 id token，可启用 `platform.tokenGenerate.enabled=true`，工具会调用 `<platform.url>/auth/v1/accesstoken` 生成 access token，id token 仍只从本地环境变量读取，不写入 values。

```yaml
platform:
  tokenEnv: ACP_PLATFORM_TOKEN
  tokenFile: global-orchestrator/state/<runId>-platform-token.env
  tokenFileEnvName: ACP_PLATFORM_TOKEN
```

当前不默认追加 `--src-tls-verify=false`。如果源仓库出现 x509 证书错误，再在 values 中显式设置：

```yaml
registry:
  source:
    tlsVerify: false
```

执行全流程使用 `all-with-retry`。Ares 容器非 0 退出或 Allure 中存在 failed/broken 时，若 `allure-report` 已完整生成，会直接进入 `report` 导出，不自动重跑；只有报告未完整生成时才按失败处理。各阶段和 `all` / `all-with-retry` 完成后只更新 state/result 和本地摘要，不自动发送企业微信通知。需要发送当前测试摘要、本地 Allure 报告包路径和临时 Web 访问地址时，显式执行 `--step notify --yes`；未配置机器人 key 或发送失败不阻断测试：

```bash
export WeChat_Robot_TOKEN='企业微信机器人 key'
# 兼容旧环境变量名：export WeChatRobot_TOKEN='企业微信机器人 key'
python3 acp-test/acp_test.py \
  --values acp-test/values/values-<runId>.yaml \
  --step notify \
  --yes
```

## 常用命令

```bash
# 只检查 values、依赖命令和必要环境变量
python3 acp-test/acp_test.py --values acp-test/values/values-<runId>.yaml --step validate

# 只同步镜像到 Global registry 的 automation 项目
python3 acp-test/acp_test.py --values acp-test/values/values-<runId>.yaml --step sync-images --yes

# 只生成 Ares env 文件，并打印脱敏内容
python3 acp-test/acp_test.py --values acp-test/values/values-<runId>.yaml --step render-env --print-redacted

# 启动 Ares 测试容器
python3 acp-test/acp_test.py --values acp-test/values/values-<runId>.yaml --step run --yes

# 查询容器状态
python3 acp-test/acp_test.py --values acp-test/values/values-<runId>.yaml --step status

# 查看日志
python3 acp-test/acp_test.py --values acp-test/values/values-<runId>.yaml --step logs --tail 200

# 等待容器结束
python3 acp-test/acp_test.py --values acp-test/values/values-<runId>.yaml --step wait

# 验证容器状态和报告完整性
python3 acp-test/acp_test.py --values acp-test/values/values-<runId>.yaml --step verify

# 输出报告路径、Allure 统计、失败用例和 Markdown 摘要
python3 acp-test/acp_test.py --values acp-test/values/values-<runId>.yaml --step report

# 显式对报告中的失败项最多重跑 retry.maxRounds 轮
python3 acp-test/acp_test.py --values acp-test/values/values-<runId>.yaml --step rerun-failed --yes

# 将当前测试摘要同步到企业微信；机器人 key 从 WeChat_Robot_TOKEN 读取，兼容 WeChatRobot_TOKEN；未配置时跳过
python3 acp-test/acp_test.py --values acp-test/values/values-<runId>.yaml --step notify --yes

# 删除测试容器，不删除报告目录
python3 acp-test/acp_test.py --values acp-test/values/values-<runId>.yaml --step cleanup --yes
```

## Step 说明

| Step | 作用 | 副作用 |
|---|---|---|
| `validate` | 校验 values、依赖命令和必要环境变量 | 无 |
| `sync-images` | 使用 `skopeo copy` 同步镜像 | 修改目标 registry，必须 `--yes` |
| `render-env` | 生成 Ares env 和脱敏 env | 写入本地 output |
| `run` | 启动 Ares Docker 容器 | 启动容器，必须 `--yes` |
| `status` | 查询容器状态和报告目录 | 无 |
| `logs` | 查看容器日志 | 无 |
| `wait` | 按 `run.pollIntervalSeconds` 周期探测容器状态；`run.waitTimeoutSeconds: 0` 表示不限制总等待时间，容器结束后立即返回 | 无 |
| `verify` | 检查容器状态和报告完整性；报告完整时，非 0 退出码和 failed/broken 作为报告结果记录，不触发自动重跑 | 无 |
| `report` | 输出报告路径、Allure 统计、失败用例和 Markdown 摘要 | 无 |
| `rerun-failed` | 显式基于报告失败项追加重跑，优先通过 `PY_KEY_EXPRESSION` 缩小范围 | 启动新容器，必须 `--yes` |
| `notify` | 将当前测试摘要发送到企业微信机器人 | 发送外部通知，必须 `--yes` |
| `cleanup` | 删除测试容器 | 删除容器，必须 `--yes` |
| `all` | `validate → sync-images → render-env → run → wait → verify → report`，完成后写入本地摘要，不自动发送通知 | 同步镜像、启动容器，必须 `--yes` |
| `all-with-retry` | `all` 基础上执行完整流程；报告完整时直接 `report`，报告未完整生成才按失败处理，不自动发送通知 | 同步镜像、启动容器，必须 `--yes` |

## 镜像同步

默认架构为 `linux/amd64`，启用远程同步时，工具会通过 SSH 在 Global master 上执行：

```bash
skopeo --override-os=linux --override-arch=amd64 copy \
  docker://mirror.invalid/automation/ares:release-4.2 \
  docker://<global-registry>/automation/ares:release-4.2 \
  --dest-tls-verify=false \
  --dest-creds=<registry-user>:<registry-password>
```

默认会为目标 Global registry 加 `--dest-creds`，凭据优先通过 Global 节点 `ac config use-cluster global && ac -n cpaas-system get secret registry-admin -o json` 获取；源端 `mirror.invalid` 默认不加 `--src-creds`，也不加 `--src-tls-verify=false`。只有 values 显式配置 `registry.destination.noAuth=true` 时才跳过目标 registry 凭据；只有 values 显式配置 `registry.source.tlsVerify=false` 时才会追加 `--src-tls-verify=false`。默认只有 Ares 镜像是必选，`qaimages:helloworld`、Service Mesh 和 Data Services 镜像都是场景镜像，`required: false` 时同步失败只记录在结果中，不阻断整体流程。

## 远程运行 Ares

如果当前 agent 机器没有 Docker，可在 values 中启用：

```yaml
runner:
  docker: nerdctl
  dockerGlobalArgs:
    - --insecure-registry
  remote:
    enabled: true
    host: 192.0.2.10
    username: root
    sshKeyFile: ~/.ssh/id_rsa
    envFile: /tmp/acp-test/<run-name>.env
  registryLogin:
    enabled: true
    registry: 192.0.2.10:11443
```

目标 registry 默认需要认证，容器运行前默认执行 `docker/nerdctl login`；启用 `registry.destination.noAuth=true` 时会跳过登录。

此模式下：

- `skopeo` 通过 SSH 在 Global master 上执行，用于同步镜像到 Global registry。
- Ares env 先在本地 `acp-test/output/` 生成，再通过 `scp` 复制到 `runner.remote.envFile`。
- `run/status/logs/wait/verify/report/cleanup` 会通过 SSH 在 Global 节点执行容器命令并读取报告状态。
- `nodeAccess.keyFile` 应填写 Docker/nerdctl 所在远程节点上的 key 路径，例如 `/root/.ssh/id_rsa`。

## Ares env

`render-env` 会把 values 转换为 Ares 需要的环境变量，包括：

- `API_URL`
- `USERNAME` / `PASSWORD` / `TOKEN`（TOKEN 可来自 env、tokenFile 或现场生成）
- `REGION_NAME`
- `CASE_TYPE`
- `TESTCASES`
- `RESOURCE_PREFIX`
- `WORKER_NUM`
- `VM_IPS`、`VM_USERNAME`、`VM_PORT`
- `VM_PASSWORD` 或 `VM_KEY`
- `IMAGE` 等镜像变量

完整 env 文件按 `KEY='value'` 形式渲染，避免特殊字符破坏 shell/env 解析；其中可能包含平台密码、TOKEN 或节点密码，只写入 `acp-test/output/`，不要提交。脱敏 env 文件用于展示和排查。

## 报告

Ares 容器默认将报告写入：

```text
/ares-report/<container-name>/
```

有效报告目录必须包含：

```text
allure-report/
```

`report` step 不复用 Ares 目录里已有的 `report.tar`，也不会在缺少 `allure-report/` 时回退打包整个报告目录。远程运行时会从 `allure-report/` 重新生成 `<container-name>-allure-report.tgz` 并通过 `scp` 拉回本地 `output.reportArchiveFile`（默认 `acp-test/output/<runName>-allure-report.tgz`）。Allure Web 服务默认关闭；只有显式设置 `runner.reportServer.enabled=true` 时才启动，并且 `bindAddress` 只允许 `127.0.0.1` 或 `::1`，应通过 SSH tunnel 访问。只有显式执行 `--step notify --yes` 时才将测试摘要发送到企业微信。

## 安全规则

- values 只保存 env var 名、token env 文件路径或当前 Global Secret 的定位信息，不保存平台密码、registry 密码、token 或节点密码。读取 `platform.tokenFile` 时不打印文件内容。
- 完整 env、state、result、docker 命令文件都在 git 忽略目录。
- 命令输出、state、result 会对已知敏感值脱敏。
- 使用 SSH key 时只挂载 key 文件路径，不读取或打印私钥内容。
