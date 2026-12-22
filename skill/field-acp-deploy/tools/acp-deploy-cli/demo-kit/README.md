# Demo 模块

每个目录用 module.yaml 声明能力与验收条件。共享调度、资源下载和任务入口保留在本层。

| 模块 | 适用环境 | 内容 |
| --- | --- | --- |
| [容器](container/README.md) | 默认 quick-create-democluster | 应用、存储、服务暴露、安全与观测、发布回滚 |
| [DevOps](devops/README.md) | 4.4.1、4.4.2、4.5.1 默认 Global | 工具、数据服务、提交至页面版本验收 |
| [Service Mesh](servicemesh/README.md) | 规划中 | 流量治理 |
| [AI](ai/README.md) | 规划中 | 模型服务 |

在 tools/acp-deploy-cli 下执行。前两条只读，部署命令要求已有通过验收的任务号。单选 DevOps 时将后两条的模块参数都改为 devops。

```sh
python3 demo-kit/modules.py list
python3 demo-kit/modules.py plan --version 4.4.2 --modules container,devops
python3 demo-kit/modules.py deploy --version 4.4.2 --modules container,devops --run-id "$run" --yes
python3 demo-kit/modules.py status --modules container,devops --run-id "$run"
```

组合部署并行启动容器和 Java 工具链。已由任务管理器完成的容器 Demo 会先做健康核对，避免重复提交。status 显示本次调度记录。

新建默认 Demo 时两个模块均启用。只装容器需明确设置 demoModules 为 [container]。已有任务请传入实际版本和任务号。
