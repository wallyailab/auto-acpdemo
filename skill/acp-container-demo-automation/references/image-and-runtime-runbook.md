# ACP 4.4 Demo 镜像与运行时固化流程

这份 runbook 固化 ACP 4.4 系列 Demo 的镜像、页面和健康检查约定。4.4.1、4.4.2 等补丁版本复用本流程；具体镜像 tag 可以由环境配置覆盖，但端口、探针和验收契约不能被覆盖项悄悄改变。

## 镜像选择

默认使用固定 tag 的公网镜像，避免 `latest` 漂移：

| 用途 | 默认镜像 | 运行时 | 说明 |
|---|---|---|---|
| 静态 Web、发布、网络策略、可观测性、HPA | `docker.io/library/nginx:1.27-alpine` | `nginx-static` | 轻量、常见、适合节点直接从公网拉取 |
| ConfigMap/Secret 注入 | `docker.io/library/busybox:1.36.1` | `busybox-httpd` | 用内置 `httpd` 和 `cgi-bin/config` 返回脱敏的注入检查结果 |
| Job/CronJob | `docker.io/library/busybox:1.36.1` | `busybox` | 只执行短任务，不提供入口页面 |

如果目标节点不能稳定访问公网，先在可联网位置把相同的完整镜像引用同步到 ACP Registry，再在配置的 `registry.images.*` 中写入内部地址。同步后必须在目标 Namespace 创建或确认匹配 Registry 的 `imagePullSecret`，并让实际 Pod 重新拉取一次；仅看到 Registry `/v2/` 返回 401 不能证明拉取权限可用。报告中记录镜像引用和 Pod `imageID`，不记录 Secret 内容。

## 运行时契约

所有提供 Web 入口的 Demo 使用容器端口 `8080`，Service 端口为 `80`、targetPort 为命名端口 `http`。Nginx 启动命令在进程启动前完成以下动作：

1. 将官方 Nginx 配置的监听端口从 80 调整为 8080。
2. 创建 `/healthz`、`/readyz`、`/version` 和 `/metrics` 文件。
3. 以 `nginx -g 'daemon off;'` 启动前台进程。

静态页面由带有 `app.kubernetes.io/managed-by=acp-autodemo` 和 `acp.autodemo/demo-id` 标签的 ConfigMap 提供。页面是英文的 ACP 客户演示页，包含工作负载交付、ConfigMap/Secret、发布恢复、可观测性和实时 endpoint 卡片；不依赖外部 CDN 或第三方 JavaScript。页面中的状态徽标会从 `/healthz` 发起实际请求。

ConfigMap/Secret Demo 使用 BusyBox 的 `cgi-bin/config`，只输出 `config_matches`、`secret_env_matches`、`secret_file_matches` 三个布尔值，不把 Secret 值放进页面、日志、报告或培训说明。页面仍使用同一套英文页面内容，便于客户从浏览器进入后继续观察配置资源。

## 固定执行顺序

1. 用已编辑的选择文件生成 Demo plan，确认每个选中 Demo 的镜像、端口、资源和依赖。
2. `preflight` 检查目标项目/Namespace、所选镜像来源（公网镜像只做地址策略检查，内部镜像检查 Registry 传输）、资源 API、StorageClass、metrics API、节点污点和入口控制器范围。
3. `plan` 输出将创建的 ConfigMap、Deployment/StatefulSet、Service、Job 或 HPA；不把页面 ConfigMap 误当成额外的可选 Demo。
4. `apply` 只提交选中的资源。已有同名资源必须先检查管理标签，拒绝接管其他 owner 的对象。
5. 等待实际 Pod Ready，检查事件中的镜像拉取结果、容器端口和探针状态；必要时用 `kubectl get pod -o jsonpath='{.status.containerStatuses[0].imageID}'` 记录实际镜像摘要。
6. `verify --exercise` 执行用户已授权的行为演练：页面健康请求、配置注入、发布到 v2 再恢复 v1、Job 完成、网络策略允许/阻断、日志/事件/指标检查。API apply 成功不能替代行为验收。
7. 更新报告和培训说明，写出实际入口、端口、镜像来源、通过项和 BLOCKED 前置条件；禁止写密码、Token、Secret 或完整 kubeconfig。

## 常见故障处理

- `ImagePullBackOff`：先看 Pod events，确认节点能访问镜像仓库、架构为 `linux/amd64`、镜像 tag 存在，再检查目标 Namespace 的 `imagePullSecret`。不要仅改成 `latest` 重试。
- `Readiness probe failed`：确认容器监听 8080、Nginx 启动命令已执行、`/healthz` 和 `/readyz` 文件存在；不要把探针删除来掩盖失败。
- 页面只显示默认 Nginx 页：确认页面 ConfigMap 已挂载到 `/usr/share/nginx/html/index.html`，并检查 Deployment 是否因为 ConfigMap/volumeMount 更新而滚动完成。
- ConfigMap/Secret 验收失败：通过 `/cgi-bin/config` 查看三个布尔值，检查环境变量和只读挂载；不要输出 Secret 的原文。
- NodePort 无法访问：确认入口模式为 `nodeport`、使用实际分配的 `nodePort`、培训电脑已连 VPN，并分别验证 Service、EndpointSlice 和节点路径。

正常 Demo 部署只读取本地系列 runbook 和配置，不访问在线文档。只有系列 runbook 缺失、镜像/包布局发生变化或用户请求超出已固化能力时，才重新核对官方文档，并在验证后更新本文件及对应系列契约。
