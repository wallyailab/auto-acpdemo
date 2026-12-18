# ACP Deploy CLI Tools

## 默认创建 Demo 集群

个人配额为 48 核、96 GiB 内存、600 GiB 磁盘。默认 Global 包含 1 台 12C24G Master 和 4 台 8C16G Worker。每台系统盘 50 GiB。ACP 4.5 以下每台数据盘 70 GiB，Installer 使用 Master。4.5 起增加 1 台 4C8G 独立 Registry 作为 Installer 主机，全部 6 台的数据盘均为 50 GiB。两种方案都用满磁盘配额，创建前核对账号剩余量。

在 CLI 根目录执行 `python3 -B -m acp_deploy_common.scenario_policy 4.4.2`，将标准输出保存为本次提交的 spec.yaml。此命令仅生成计划。执行前检查系列 profile 和对应补丁的 AC 清单。Registry 不加入 Kubernetes，Console 入口始终使用 Master。默认场景不创建独立 Workload。使用旧版一主三工作节点 Workload 演示套件时需显式选择 `quick-create-acp`。


这是 `field-acp-deploy` skill 随包分发的底层工具目录。Skill 负责自然语言交互和阶段判断，工具负责可重复执行。

## 目录

```text
acp_deploy_common/     # 状态、结果、脱敏、命令执行和只读检查公共模块
acp-verify/            # Global / Kubernetes / Console 通用只读检查 CLI
instance-manager/      # 云主机创建与状态台账
node-initializer/      # 复制并执行 installer/res/init.sh
platform-installer/    # 生成 installer API 配置并提交 /api/config
workload-cluster/      # 生成并创建业务 / Workload / Region 集群 YAML
cluster-extensions/    # 推送扩展包并安装 Cluster Plugin / Operator
acp-test/              # 同步 Ares/测试镜像并运行平台 API 自动化测试
notifier/              # 企业微信等通知工具
global-orchestrator/   # 上层编排器，生成下游 values 并按阶段调用工具
```

## 运行约定

从本目录作为工作目录运行：

```bash
cd tools/acp-deploy-cli
python3 global-orchestrator/global_orchestrator.py --help
python3 acp-verify/acp_verify.py --help
```

这样示例 values 中的相对路径会指向本目录下的工具和状态文件。

## 依赖

```bash
python3 -m pip install -r requirements.txt
```

ACP installer/core 默认通过 SSH 在 Global 节点从 ctyun ZOS 大版本目录精确下载 x86 包；Global 安装的 Kubernetes/CRI 镜像仓库由 `profiles/acp/<major>.<minor>.yaml` 按完整 ACP 版本注入下游 values，ACP 4.0 系列使用 `ait/kube-node` 和 `ait/cri-containerd`，不得依赖 `platform-installer` 的通用 `acp/*` 默认值；显式 `global.version.kubernetesRepository` / `criRepository` 仍可覆盖。`cluster-extensions` 仍默认通过 SSH 在 Global 节点安装并执行 `/usr/bin/violet`；精确 `packagePath` 优先；只有显式启用 Marketplace 回退时才通过 `violet.ac.*` 下载，再执行 `violet push`。AC token、平台认证和 registry 凭据都通过环境变量提供；values 中只保存 env var 名，不保存明文 token 或密码。

单节点快速 Global-only 使用 `scenarios/quick-create-global.yaml` 展开，并从 `global-orchestrator/values/quick-global-values.template.yaml` 生成唯一 runId 的运行 values。OS 必须按 ACP 版本策略选择：4.4 以下为 Kylin V10 SP3，4.4 及以上为 Kylin V11；再从 image catalog 解析对应公共镜像。拓扑为 1 台 16C32G/50G Global control-plane；跳过 Workload、NFS、普通可选扩展和 API automation，扩展不会自动补齐；需要 `i18n-zh`、`gatewayapi-plugin` 或 `web-cli` 时，用户必须在能力计划中显式选择。Kylin V10/V11 公共镜像映射来自目标区域 `GET /v4/image/list` 的实时查询结果，维护在 `instance-manager/image-catalog.json`。

`workload-cluster` 默认实时读取当前 Global 的 `cpaas-system/registry-admin` Secret 作为目标 registry 凭据，避免多套 ACP 复用错误密码。`acp-test` 镜像同步默认通过 SSH 在 Global master 上执行 `skopeo`，从无需认证的 `mirror.invalid` 拉取 Ares/测试镜像，并使用当前 Global 的 `registry-admin` Secret 推送到平台 `11443` registry 的 `automation` 项目；只有目标 registry 明确无需认证时才设置 `registry.destination.noAuth=true`。只有源仓库出现 x509 证书错误时，才在 values 中显式设置 `registry.source.tlsVerify=false` 追加 `--src-tls-verify=false`。

`notifier` 当前支持手工发送企业微信机器人通知，机器人 key 默认从 `WeChat_Robot_TOKEN` 读取并兼容旧名 `WeChatRobot_TOKEN`，工具内部拼接 webhook URL；不要把 token 或完整 webhook 写入 values、state 或日志。公共 state 只持久化阶段状态，不发送通知；自动流程只在全部云主机开通完成和 Global 完整 `all` 流程完成时外发，`instance-manager` 支持用 `--no-notify` 交给上层汇总，未配置或发送失败时跳过，不影响原任务退出码。

`instance-manager` 创建云主机前必须导入 ctyun-relay AK/SK。relay 给每个用户发一对个人 AK/SK，endpoint 固定为 `https://relay.invalid`，真实子账号凭证由 relay 代签转发，用户拿不到也不需要。

向环境管理员申请个人凭据。

推荐在同一个 shell 中执行：

```bash
export CTYUN_RELAY_AK='你的 relay AK'
export CTYUN_RELAY_SK='你的 relay SK'
```

脚本也兼容 `CTYUN_AK/CTYUN_SK`、`AK/SK`、`ak/sk`，但推荐使用 `CTYUN_RELAY_AK/CTYUN_RELAY_SK`。

如果由 Claude Code 调用这些工具，推荐在启动 `claude` 前 export，让 Claude Code 进程和后续 Bash 工具继承环境变量。Claude settings 的 `env` 字段也支持配置环境变量，但 AK/SK 是敏感凭据，不推荐写入普通 settings；如必须长期配置，只能放在本机私有且不会提交的配置中。不要把 AK/SK 写入 values、state 或 git。

## 通用检查与状态

只读检查优先使用 `acp-verify/acp_verify.py`，不要临时生成 Python / shell 检查脚本。公共模块 `acp_deploy_common` 提供 state/result 写入、命令输出 tail、脱敏和 Kubernetes / installer / Console 检查能力。state/result 文件会尽量设置为 `0600`，且不应包含明文密码、AK/SK、私钥内容、registry secret 或 kubeconfig 内容。

## 生成物

## 按需包解析与服务暴露

Core 组件直接使用平台目录。需另行上传的扩展按 ACP 完整补丁版本的下载清单确定唯一安装包，再使用内网目录定位同名文件。缺项或匹配多项时停止。

```bash
python3 package-resolver/package_resolver.py --manifest ../../references/acp-4.4.2-package-manifest.txt --select-component gatewayapi-plugin:4.4:amd64 --resolve --output gatewayapi-resolution.json
```

Envoy Gateway + MetalLB 的地址预约、资源渲染、apply 和验证由
`service-exposure/service_exposure.py` 提供；地址池使用 CTYUN 预约返回的
地址，不能填普通节点 IP。详见 `../../references/capability-dependency-workflow.md`。

运行过程中会生成：

```text
acp-verify/state/*.json
instance-manager/instances-state.json
global-orchestrator/state/*.json
node-initializer/state/*.json
node-initializer/values/generated-*.yaml
platform-installer/state/*.json
platform-installer/values/generated-*.yaml
workload-cluster/output/*.yaml
workload-cluster/state/*.json
workload-cluster/values/values-*.yaml
cluster-extensions/output/*.yaml
cluster-extensions/state/*.json
cluster-extensions/values/values-*.yaml
acp-test/output/*
acp-test/state/*.json
acp-test/values/values-*.yaml
notifier/state/*.json
notifier/output/*
```

这些是运行状态，不是 skill authoring 源内容。排查时可以读取，正常维护时应优先改 `global-orchestrator/values/values-*.yaml`。
