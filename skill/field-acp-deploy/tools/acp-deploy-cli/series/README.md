# 当前支持 4.4.x 与 4.5.x

4.0 至 4.3 仅保留历史配置，不提供部署适配。4.4.1 已验证离线计划，4.4.2、4.5.1 和 4.5.2 有实机记录。

# ACP 系列流程

以 major.minor 为适配边界。同系列补丁默认复用流程和模板。下表列出当前文件位置与实测记录。每个系列都有一个 acp-系列.yaml，关联 profiles/acp 下同名配置、操作系统策略和安装步骤。表格描述现有本地配置。profile-only 表示按仓库配置推导，尚未完成该系列官方基线复核和本轮真机验收。

| 系列契约 | 默认 Kylin | Kubernetes / CRI 仓库前缀 | 安装策略 | 已有证据 |
|---|---|---|---|---|
| [4.0](4.0/contract.yaml) | V10 SP3 | ait | 显式 base、acp，兼容配置源自 4.2 | profile-only |
| [4.1](4.1/contract.yaml) | V10 SP3 | ait | 显式 base、acp，兼容配置源自 4.2 | profile-only |
| [4.2](4.2/contract.yaml) | V10 SP3 | ait | 显式 base、acp | profile-only |
| [4.3](4.3/contract.yaml) | V10 SP3 | ait | 使用该版本安装器的产品选择 | profile-only |
| [4.4](4.4/contract.yaml) | V11 | acp | setup 前按 Core 和清单对齐 8 个必需组件 | 4.4.1 与 4.4.2 有清单，4.4.2 实测完整演示 |
| [4.5](4.5/contract.yaml) | V11 | acp | [独立仓库，Master 启动安装器](4.5/README.md) | 4.5.1，8 个扩展，实验规格 |

## 执行顺序

1. 在 CLI 根目录运行 `python3 series-plan.py 4.4`。检查系列、仓库、产品、默认镜像、阶段和验证项。选择其他 OS 时按 [兼容策略](../scenarios/os-compatibility.yaml) 复核。4.4 和 4.5 的 Ubuntu 规则不同。
2. 执行 `python3 series-plan.py 4.4.2 --check`。归一化 v 前缀，读取完整补丁版本的清单并检查 Core。实际安装仍需检查仓库可达性及包内容。没有清单时把本次 AC 包名清单放到 references/acp-完整版本-package-manifest.txt，再复查。禁止用相邻版本补齐。
3. [场景任务](../../../references/scenario-workflow.md) 在创建机器前写入 series-plan.json。按选定拓扑初始化节点，下载对应 Core。Global 与 Workload 使用相同仓库策略。未声明预装项的系列不会自动套用 4.4 的包列表。首次使用 profile-only 系列时检查该版本 Core 对预装项的要求，发现差异先更新契约和 profile。
4. 依次完成安装、Global 验收、按需创建及验收 Workload。检查实际节点、系统模块、控制台登录。未请求的插件、通知和 Demo 不自动执行。
5. 仅完整演示执行 `python3 series-plan.py 4.4.2 --delivery`。可复用补丁由 deliveryPatches 明确列出。新增补丁要匹配镜像、Operator、CR、存储和 Tekton API，再以真实提交完成验收。当前完整 DevOps 入口仍按明确列出的补丁放行。

系列规划使用本地文件。新增系列、包结构变化或本地证据不足时需补充对应版本依据，记录实测范围。版本契约中的 verified 指文档基线，单次实际运行以该次报告为准。
