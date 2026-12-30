# ACP Demo 选择清单

只选想演示的功能，子项自动带上。4.4.1 和 4.4.2 默认选应用部署、服务暴露、Java 发布看板和网格流量治理。4.5.1 请将网格流量治理置 0。用户点名某一项时只选该项及其依赖，其余置 0。无需逐个确认 Kubernetes 资源。

| 选择 | 模块 | Demo | 自动包含 | 验收 |
|---:|---|---|---|---|
| 1 | 容器 | 应用部署 | Deployment、Service、ConfigMap、Secret、StatefulSet、默认 TopoLVM、PVC、指标 API、HPA、Job、CronJob | 应用就绪、配置与密钥注入、卷绑定、HPA 已创建、Job 完成、CronJob 存在 |
| 1 | 容器 | 服务暴露 | 应用部署、天翼云预约 IP、MetalLB、Envoy Gateway、LoadBalancer、Gateway、HTTPRoute | 外部地址可用，请求到达应用 |
| 0 | 容器 | 安全与可观测性 | ServiceAccount、Role、RoleBinding、NetworkPolicy、日志、事件、指标 | 核对授权、网络策略与观测结果 |
| 0 | 容器 | 发布与回滚 | Deployment 滚动更新、版本历史、回滚 | 演练后核对版本和服务恢复 |
| 1 | DevOps | Java 发布看板 | GitLab、Nexus、Maven、SonarQube、Buildah、Harbor、Tekton、Connectors、Kubernetes、Webhook、定时触发、自定义 Hub 目录 | 质量门禁通过，镜像摘要与部署一致，页面提交号与 GitLab 一致 |
| 1 | Service Mesh v2 | 网格流量治理 | Multus、Operator、IstioCNI、Istio、独立 acp-mesh | Sidecar 就绪，默认路由 v1，灰度请求 v2 |

服务暴露会自动补选应用部署。容器的发布与回滚可单独演示。[Service Mesh v2](../tools/acp-deploy-cli/demo-kit/servicemesh/README.md) 可单独运行。AI 暂未提供可执行场景。

## DevOps · Java 发布看板

适用于 ACP 4.4.1、4.4.2、4.5.1 的 quick-create-democluster 单集群 Global，使用 acp-java 命名空间。只演示 DevOps 时将前四行设为 0，最后一行设为 1。组合演示默认勾选应用部署、服务暴露和 Java 发布看板。

- **构建和发布**　GitLab 拉取代码，Maven 通过 Nexus 获取依赖并执行单元测试，使用 PVC 缓存。SonarQube 质量门禁通过后，Buildah 构建镜像并推送到 Harbor，Kubernetes 按摘要滚动发布。
- **四种运行方式**　手动执行、GitLab main 分支推送触发、CronJob 定时触发、从 Artifact Hub Shim 的自定义目录解析 Task 和 Pipeline。定时任务默认暂停，组合入口自动同步目录。
- **页面验收**　对照 GitLab 提交号与看板版本，点击“发起请求”验证 Java 接口。核对五个连接器、缓存卷、扫描结果和实际部署镜像。
- **环境准备**　先按 [Java 工具链说明](../tools/acp-deploy-cli/demo-kit/devops/README.md) 核对 PostgreSQL、Redis、工具实例和连接器服务。清单生成计划，执行模块入口后按依赖并行安装工具链。

## 执行说明

在 Field skill 根目录使用下列命令。实际执行时选用本次的五列清单和独立输出文件。

```bash
python3 tools/acp-deploy-cli/demo-plan.py --catalog references/demo-catalog.yaml \
  --selection references/demo-selection.md --namespace acp-demo-workloads --output demo-plan.json
```

- 容器快速流程固定使用 acp-demo-project 和 acp-demo-workloads。独立规划可用 --project 和 --namespace 指定。目标集群、版本、机器和网络需另行核对。
- 对照原表检查 selected，空计划不执行。服务暴露会自动补选应用部署并标记 autoSelected。仅选 Gateway 路由也会走完整外部入口流程，执行前核对扩展和地址申请的授权范围。
- 检查 unresolvedDependencies 和 unsupportedExecutions。旧清单仍可单选任务、持久化存储或 Gateway 路由。未实现的模型服务不列入推荐项。READY 仅表示目录能解析，仍需检查目标环境。
- 选中 DevOps 时按[模块入口](../tools/acp-deploy-cli/demo-kit/README.md)执行，单选使用 devops，组合使用 container,devops。新建组合任务时将 scenarioOverrides 合并到场景 spec，保留默认 Demo 标记。组合入口按完整容器模块并行运行，不按表内细项裁剪。
- 容器细项使用计划中的 containerDemoIds（已去重），交给 acp-container-demo-automation。平台入口由 Field 按 [4.4 Demo 流程](../tools/acp-deploy-cli/demo-kit/container/deployment.md) 处理。
