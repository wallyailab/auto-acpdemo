# Demo 模块

每个目录用 module.yaml 声明能力与验收条件。共享调度、资源下载和任务入口保留在本层。

| 模块 | 适用环境 | 内容 |
| --- | --- | --- |
| [容器](container/README.md) | 默认 quick-create-democluster | 应用、存储、服务暴露、安全与观测、发布回滚 |
| [DevOps](devops/README.md) | 4.4.2 quick-create-acp 的 workload-1 | 工具、数据服务、提交至页面版本验收 |
| [Service Mesh](servicemesh/README.md) | 规划中 | 流量治理 |
| [AI](ai/README.md) | 规划中 | 模型服务 |

在 tools/acp-deploy-cli 下执行。前两条只读，部署命令要求已有通过验收的任务号。单选 DevOps 时将后两条的模块参数都改为 devops。

```sh
python3 demo-kit/modules.py list
python3 demo-kit/modules.py plan --version 4.4.2 --modules container,devops
python3 demo-kit/modules.py deploy --modules container,devops --run-id "$run" --yes
python3 demo-kit/modules.py status --modules container,devops --run-id "$run"
```

组合部署最多同时执行五个调度步骤。准备环境与盘点扩展同时启动。工作空间、网络、数据服务和工具各自满足依赖后立即推进。服务就绪检查并行运行。失败只阻断依赖它的步骤，整体标记 BLOCKED。含 DevOps 的 status 读取上次调度快照，不会实时探测集群。五分钟汇报不参与调度。
