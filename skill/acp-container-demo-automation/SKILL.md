---
name: acp-container-demo-automation
description: 在已有 Alauda Container Platform（ACP）上按需规划、部署、验证和清理容器演示应用，生成验收报告和客户培训说明。新建集群或安装平台依赖由 field-acp-deploy 处理。
metadata:
  short-description: ACP 容器演示与行为验收
---

# ACP 容器演示

在已有 ACP 上部署指定应用。新建环境、补装 Gateway、MetalLB 或默认存储类时走 [Field 部署](../field-acp-deploy/SKILL.md)。默认 4.4.x Global 演示由 Field 统一生成配置，勿直接套用通用示例。

## 容器应用入口

默认通过 ACP **Applications（应用）** 创建。每个 Demo 作为一个 Application，将 Deployment、Service 等作为 componentTemplates 一次提交。默认五项为 acp-demo-web-basic、acp-demo-config-secret、acp-demo-jobs、acp-demo-stateful-storage、acp-demo-hpa。按依赖分支并发提交。Workloads 用于查看底层实例和排障。独立 RBAC 和平台基础设施按原流程处理。

仅用户明确要求原生工作负载时，独立入口才设置 acp.deployment_mode 为 workloads。Applications 接口异常、组件不支持、同名组件脱离应用或归属不符时停止该项，禁止回退直建 Deployment 或自动接管旧资源。交付前核对应用及全部组件归属，并完成原有功能验收。既有 Workloads 迁移须单独规划，避免影响服务及持久卷。

## 从选择到验收

在本 skill 目录执行。运行依赖见 `scripts/requirements.txt`。

1. 已有 Field 计划时使用去重的 `containerDemoIds`。独立请求用 `python3 scripts/acp_demo.py list` 核对 ID，或读取[功能清单](references/container-function-inventory.md)。仅明确要求全部时用 all。
2. 独立运行时从[配置模板](references/env.example.yaml)复制 env.yaml，设置端点、项目、集群、业务命名空间和镜像。按[访问说明](references/acp-api-notes.md)通过环境变量加载凭据。检查命名空间的项目标签、同名资源的管理及 Demo 标签、[镜像与探针](references/image-and-runtime-runbook.md)。
3. 依次执行下列命令，每步核对结果。仅计划时执行第一行。缺少平台依赖时按[依赖手册](../field-acp-deploy/tools/acp-deploy-cli/demo-kit/container/dependencies.md)补装后重验，保留原选择。

```bash
python3 scripts/acp_demo.py plan --config env.yaml
python3 scripts/acp_demo.py preflight --config env.yaml
python3 scripts/acp_demo.py apply --config env.yaml
python3 scripts/acp_demo.py verify --config env.yaml
```

## 交付边界

- 逐项检查就绪副本、镜像 ID、事件、任务完成和定时调度记录。模拟结果与 APPLIED 都不能证明现场可用。
- 仅在已授权临时变更时使用 `verify --exercise`。普通验证未演练的项目应单列。持久化需验证重建后数据，HPA 采集指标不代表已完成负载扩缩容。
- 根据[交付说明](references/demo-documentation.md)和[模板](references/demo-guide.template.md)整理记录。按[反馈规则](../field-acp-deploy/references/demo-handoff.md)返回实际验证的应用链接。选择服务暴露时必须验证 Gateway，NodePort 仅供排障。
- 仅按用户指定 ID 执行 `destroy --config env.yaml --demo ID`，复核资源归属，说明剩余卷，不删除共享项目和平台组件。

默认 Global 演示通过 Field 快速入口预备镜像，参见[自动排障与续跑](../field-acp-deploy/references/quick-start.md#自动排障与续跑)。独立应用模式沿用目标环境的镜像配置。

仅业务演示镜像可使用公网来源。平台及其功能依赖只用 ACP 对应安装包，经 Field 安装流程处理。

### 已有应用复用

重复部署时核对 Applications 关联组件及声明字段。忽略运行标识、平台默认字段与 HPA 接管的副本数。出现配置差异时仅报告字段路径，停止复用。先确认变更来源，再通过平台 Applications 更新并重新验收。禁止自动覆盖或删除重建。
