# Demo 模块

发布包不含日志 Quickstart 安装包。只有在私有运行目录另行放入匹配的官方包后，4.4.1、4.4.2 和 4.5.1 的容器场景才会自动安装日志。4.5.2 不启用日志。

每个目录用 module.yaml 声明能力与验收条件。共享调度、资源下载和任务入口保留在本层。

| 模块 | 适用环境 | 内容 |
| --- | --- | --- |
| [容器](container/README.md) | 默认 quick-create-democluster | 应用、存储、服务暴露、安全与观测、发布回滚 |
| [DevOps](devops/README.md) | 4.4.1、4.4.2、4.5.1、4.5.2 默认 Global | 工具、数据服务、提交至页面版本验收 |
| [Service Mesh](servicemesh/README.md) | 4.4.1 / 4.4.2 / 4.5.2 | Sidecar 注入和请求头灰度路由 |
| [AI](ai/README.md) | 规划中 | 模型服务 |

在 tools/acp-deploy-cli 下执行。前两条只读，部署命令要求已有通过验收的任务号。单选 DevOps 时将后两条的模块参数都改为 devops。

```sh
python3 demo-kit/modules.py list
python3 demo-kit/modules.py plan --version 4.4.2 --modules container,devops,servicemesh
python3 demo-kit/modules.py deploy --version 4.4.2 --modules container,devops,servicemesh --run-id "$run" --yes
python3 demo-kit/modules.py status --modules container,devops,servicemesh --run-id "$run"
```

组合部署并行启动容器和 Java 工具链。已由任务管理器完成的容器 Demo 会先做健康核对，避免重复提交。status 显示本次调度记录。

4.4.1、4.4.2、4.5.2 新建默认 Demo 同时启动三个模块，4.5.1 保留容器和 DevOps。只装容器需明确设置 demoModules 为 [container]。已有任务请传入实际版本和任务号。

ACP 4.4.1 / 4.4.2 / 4.5.1 新建默认 Demo 或仅选容器时自动预取、推送并部署[单节点 ClickHouse 日志 PoC](logging/README.md)，与 Prometheus 并行。默认使用 Worker 本地目录，不等待 TopoLVM。只准备包时用 `loggingPackages: true`。
