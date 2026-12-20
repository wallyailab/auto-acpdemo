# Demo 模块

每个目录用 module.yaml 声明能力与验收条件。共享调度、资源下载和任务入口保留在本层。

| 模块 | 适用环境 | 内容 |
| --- | --- | --- |
| [容器](container/README.md) | 默认 quick-create-democluster | 应用、存储、服务暴露、安全与观测、发布回滚 |
| [DevOps](devops/README.md) | 4.4.2 默认 Global | 工具、数据服务、提交至页面版本验收 |
| [Service Mesh](servicemesh/README.md) | 规划中 | 流量治理 |
| [AI](ai/README.md) | 规划中 | 模型服务 |

在 tools/acp-deploy-cli 下执行。前两条只读，部署命令要求已有通过验收的任务号。单选 DevOps 时将后两条的模块参数都改为 devops。

```sh
python3 demo-kit/modules.py list
python3 demo-kit/modules.py plan --version 4.4.2 --modules container,devops
python3 demo-kit/modules.py deploy --modules container,devops --run-id "$run" --yes
python3 demo-kit/modules.py status --modules container,devops --run-id "$run"
```

组合部署并行启动容器和 Java 工具链。已由任务管理器完成的容器 Demo 会先做健康核对，避免重复提交。status 显示本次调度记录。

新建 4.4.2 默认任务时，仅在明确选择两个模块时，将下面字段写入启动前的场景 spec，保留 default-demo.enabled 标记。选择清单生成的 scenarioOverrides 提供同一字段。任务管理器在平台验收后直接启动组合部署。未设置该字段时保持默认容器流程。

```yaml
demoModules: [container, devops]
```

并发上限、资源和恢复方式见 [Java 工具链](devops/README.md)。
