# ACP Demo 选择清单

只选想演示的功能，子项自动带上。默认选前两项。用户点名某一项时只选该项及其依赖，其余置 0。无需逐个确认 Kubernetes 资源。

| 选择 | 模块 | Demo | 自动包含 | 验收 |
|---:|---|---|---|---|
| 1 | 容器 | 应用部署 | Deployment、Service、ConfigMap、Secret、StatefulSet、默认 TopoLVM、PVC、指标 API、HPA、Job、CronJob | 应用就绪、配置与密钥注入、卷绑定、HPA 已创建、Job 完成、CronJob 存在 |
| 1 | 容器 | 服务暴露 | 应用部署、天翼云预约 IP、MetalLB、Envoy Gateway、LoadBalancer、Gateway、HTTPRoute | 外部地址可用，请求到达应用 |
| 0 | 容器 | 安全与可观测性 | ServiceAccount、Role、RoleBinding、NetworkPolicy、日志、事件、指标 | 核对授权、网络策略与观测结果 |
| 0 | 容器 | 发布与回滚 | Deployment 滚动更新、版本历史、回滚 | 演练后核对版本和服务恢复 |
| 0 | DevOps | 端到端流水线 | GitLab、SonarQube、Nexus、Harbor、Tekton | 提交、门禁、制品、镜像与页面版本一致 |

Service Mesh、AI 暂未提供可执行场景。按[模块目录](../tools/acp-deploy-cli/demo-kit/README.md)选择部署入口。此表的容器功能用于细项规划，联合套件按 workload-1 固定场景运行。

应用部署包含多个示例工作负载，PVC 由 StatefulSet 挂载。服务暴露自动补齐应用，无需重复选择。外部地址和扩展需核对授权。发布与回滚是 Kubernetes 演示，完整 Tekton 流水线另走 [4.4.2 交付套件](../tools/acp-deploy-cli/demo-kit/devops/delivery/README.md)，先检查场景适配。

## 执行说明

在 Field skill 根目录使用下列命令。实际执行时选用本次的五列清单和独立输出文件。

```bash
python3 tools/acp-deploy-cli/demo-plan.py --catalog references/demo-catalog.yaml \
  --selection references/demo-selection.md --namespace acp-demo-workloads --output demo-plan.json
```

- 快速流程固定使用 acp-demo-project 和 acp-demo-workloads。独立规划可用 --project 和 --namespace 指定。目标集群、版本、机器和网络需另行核对。
- 对照原表检查 selected，空计划不执行。服务暴露会自动补选应用部署并标记 autoSelected。仅选 Gateway 路由也会走完整外部入口流程，执行前核对扩展和地址申请的授权范围。
- 检查 unresolvedDependencies 和 unsupportedExecutions。旧清单仍可单选任务、持久化存储或 Gateway 路由。未实现的模型服务不列入推荐项。READY 仅表示目录能解析，仍需检查目标环境。
- 使用计划中的 containerDemoIds（已去重），交给 acp-container-demo-automation。平台入口由 Field 按 [4.4 Demo 流程](../tools/acp-deploy-cli/demo-kit/container/deployment.md) 处理。
