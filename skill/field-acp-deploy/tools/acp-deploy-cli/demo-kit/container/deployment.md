# ACP 4.4 Demo 部署基线

这是 ACP 4.4 系列的本地 Demo runbook。4.4.1、4.4.2 等补丁版本复用本文件；包版本仍从各自完整版本 AC 下载清单解析。正常 Demo 部署不访问在线文档。只有本 runbook 未覆盖、系列契约过期或用户请求新的能力时，才核对文档并更新本文件及 `series/4.4/contract.yaml`。

参阅[镜像与运行时](image-and-runtime-runbook.md)。自动部署每次从 GitHub 锁定的提交下载所需 Demo 业务镜像并校验 SHA256。下载或校验失败立即阻塞，禁止复用旧缓存或回退到公网直拉。平台组件和 Operator 使用对应安装包。静态页面必须是英文客户演示页，Web 容器统一监听 8080，并在启动时生成 `/healthz`、`/readyz`、`/version`、`/metrics`；不得用删除探针或替换成默认 Nginx 欢迎页的方式规避验收。

## 4.4.x 全套演示的边界

使用 [demo-kit](../devops/README.md) 时，基础容器用套件内固定运行时，独立的 [delivery-live](../devops/delivery/README.md) 负责交付应用。下面的英文静态页面、ConfigMap 和指标要求适用于基础容器示例。发布页验收使用提交号、版本和健康检查。动态存储、Gateway 和 MetalLB 分项记录，静态卷通过不能代替动态存储授权，NodePort 通过不能代替 VIP 访问。

## 默认 Global 集群的 Demo 依赖

在 ACP 4.4.x quick-create-democluster 上部署 Demo 时，按[依赖安装与验收流程](dependencies.md)执行 global-demo.py deploy。选中应用部署、服务暴露或持久化存储后自动补齐对应依赖。预检发现缺少存储类、指标 API 或网关时进入安装流程。保留原始选择并逐项验收。NodePort、预约成功、Operator 就绪和资源提交均不能代替用户侧访问与 PVC 实测。任何选中项未完成都须说明阻塞点，禁止报告全部完成。

## 选择与执行

按 [选择说明](../../../../references/demo-selection.md) 生成计划，以 [目录](../../../../references/demo-catalog.yaml) 的 execution 字段分派任务。先验证目标集群、项目和命名空间的关联，命名空间须带有 `cpaas.io/project=<project>` 标签。一次运行中的应用使用同一项目和命名空间。

容器部分按 acp-container-demo-automation 的流程预检、规划、提交和验收。仅在获准演练时开启 --exercise。默认 Global 从内网安装包补装存储并复验。指标服务由平台提供，缺失时阻断。补装失败再将对应模块标记为 BLOCKED。PVC Bound、HPA 存在都不足以证明重启持久性或负载扩缩容。

## 服务暴露与 Gateway 路由

默认 Global 使用 global-demo.py；下文 demo-deploy.py 供其他场景单独执行。它不会部署容器目录中的全部应用。计划包含应用部署时，先确认同集群同命名空间的 acp-demo-web Service 和 EndpointSlice 有可用后端。

1. 复用已安装的 Gateway API，使用 Core 提供的 MetalLB 插件及 Envoy Gateway Operator。无需单独的 Core 包路径，设置 push.enabled=false。
2. 复用已核实的预约文件，或提供目标 regionID、vpcID、subnetID 申请 CTYUN 地址。不能把普通节点地址当作地址池。
3. 执行器先取得预约，再安装扩展、渲染并提交资源、验证结果。若扩展已全部就绪，可用 --skip-extension-install 避免重复安装。失败后核查已预约地址和已创建资源，重试时复用本次记录。
4. 核对 MetalLB 地址宣告、Service 外部地址、Gateway Programmed、HTTPRoute Accepted 和实际外部 HTTP 响应。只在证据齐备后报告通过。

ACP 4.4 的 Envoy Gateway Operator 使用 Alauda 自定义控制器：创建 `envoy-gateway.alauda.io/v1/EnvoyGatewayCtl`（默认实例 `envoy-gateway-operator/cpaas-default`），等待它生成并拥有 `GatewayClass` `envoy-gateway-operator-cpaas-default`，再使用 controller name `gatewayapi.cpaas.io/envoy-gateway-operator-cpaas-default` 创建 Gateway。不要预先创建同名 GatewayClass；Helm ownership 冲突会使 EnvoyGatewayCtl 进入 `ReleaseFailed`。通用 Envoy Gateway controller name `gateway.envoyproxy.io/gatewayclass-controller` 在该发行版中不会被处理，Gateway 会停留在 `Waiting for controller`。单节点 Global 的控制面 taint 会阻塞 certgen/Envoy Pod，部署前应确保受管插件 Pod 有 `Exists` toleration，不要为 Demo 修改共享节点污点。MetalLB Operator 安装完成后还必须创建 `metallb.io/v1beta1/MetalLB` 实例；只有 controller、speaker 全部 Ready，`IPAddressPool`、`L2Advertisement` 和 LoadBalancer 外部地址才算完成。

以下示意从 Field skill 根目录运行，使用已有预约文件，尖括号内容需替换。

```bash
python3 tools/acp-deploy-cli/demo-deploy.py \
  --plan <demo-plan.json> \
  --extensions-values tools/acp-deploy-cli/cluster-extensions/values/values-extensions-<runId>.yaml \
  --reservation tools/acp-deploy-cli/service-exposure/output/<runId>-reservation.json \
  --manifest tools/acp-deploy-cli/service-exposure/output/<runId>-manifest.yaml \
  --external-url http://<reserved-ip>/
```

缺少精确包路径、有效地址预约或外部 HTTP 验收证据时，状态必须为 `BLOCKED` 并说明缺项；不能把“未执行”写成成功。

如果没有 reservation 文件，`demo-deploy.py` 可以在同一次执行中接收 `--region-id`、`--vpc-id`、`--subnet-id`，调用 CTYUN relay 申请地址并继续渲染；申请失败仍必须保持 `BLOCKED`。

## 4.4 镜像与页面验收清单

- `plan` 中的 Web 镜像必须是完整、固定 tag 的公网镜像或其内部镜像副本；不使用 `latest`。
- Pod Ready 前必须看到实际镜像拉取成功，并检查容器监听端口为 8080；Nginx 默认 80 不能直接当作 ACP Demo 端口。
- 根路径必须返回英文客户页面，页面包含实际的工作负载、配置、发布和可观测性说明，且不依赖外部 CDN。
- `/healthz`、`/readyz` 返回 HTTP 200；`/version` 和 `/metrics` 有预期内容；ConfigMap/Secret Demo 的 `/cgi-bin/config` 只返回三个布尔结果。
- 访问路径、NodePort 或 LoadBalancer 外部地址、镜像来源、imageID 和通过/BLOCKED 原因都写入交付报告；浏览器或 HTTP 实测未完成时不能宣告 Demo 完成。

## 4.4 环境已知边界

- 历史测试环境中的 ALB Controller 只监听 `cpaas-system` 项目命名空间范围；业务 Namespace 的 Ingress 不能默认视为可用。私网演示优先使用实际可验证的 NodePort，或显式使用已验证的 Gateway/LoadBalancer 链路。
- Registry `/v2/` 返回 401 只证明传输可达，不证明新 Pod 能拉取镜像。优先使用目标 Namespace 的 imagePullSecret，并在 Pod 实际拉取时验收。
- 共享的 Global/系统资源不归 Demo owner 管理；清理只删除带 Demo 管理标签的资源。
- 不因为 Demo 依赖缺失而自动安装监控、存储、日志或其它平台插件；依赖必须由用户选择或明确授权。
