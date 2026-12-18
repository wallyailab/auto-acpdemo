# ACP 容器功能清单

常规部署使用[简版选择清单](../../field-acp-deploy/references/demo-selection.md)。此表仅用于逐项核对高级需求，列出的功能不一定支持自动部署。主表只保留短依赖标签，避免把长技术说明塞进单元格。每个标签的完整含义见“依赖标签字典”。`首期建议`适合客户现场演示，`可选 Demo`适合方案验证，`平台运维`通常需要集群管理员权限或额外基础设施。

## 1. 工作负载

| 选择 | 功能 | 主要资源/操作 | 建议级别 | Demo 重点 | 依赖标签 |
|---:|---|---|---|---|---|
| 0 | Pod | 创建、查看、删除、重启 | 首期建议 | Pod 状态和容器状态 | API、镜像、调度、网络、RBAC |
| 0 | Deployment | 副本、滚动更新、暂停、恢复 | 首期建议 | Web 应用发布 | API、镜像、调度、平台组件 |
| 0 | ReplicaSet | 副本控制和关联关系 | 可选 Demo | Deployment 底层关系 | API、镜像、调度、平台组件 |
| 0 | StatefulSet | 有状态副本、稳定名称 | 首期建议 | PVC 和 Pod 重建 | API、镜像、调度、网络、存储 |
| 0 | DaemonSet | 每节点运行一个 Pod | 首期建议 | 节点级代理或日志采集 | API、镜像、调度 |
| 0 | Job | 一次性任务、重试 | 首期建议 | 数据处理任务 | API、镜像、调度、平台组件 |
| 0 | CronJob | 定时任务、并发策略 | 首期建议 | 周期性任务 | API、调度、平台组件 |
| 0 | Init Container | 初始化依赖和数据 | 可选 Demo | 启动前准备 | API、镜像、网络 |
| 0 | 多容器 Pod | Sidecar、共享卷 | 可选 Demo | 代理或日志 Sidecar | API、镜像、调度 |

## 2. 配置、镜像和应用管理

| 选择 | 功能 | 主要资源/操作 | 建议级别 | Demo 重点 | 依赖标签 |
|---:|---|---|---|---|---|
| 0 | ConfigMap | 环境变量、文件挂载、更新 | 首期建议 | 配置变更 | API |
| 0 | Secret | 环境变量、文件挂载 | 首期建议 | 敏感配置注入 | API、RBAC |
| 0 | 镜像拉取凭据 | imagePullSecret | 首期建议 | 内部 Registry | API、镜像、网络、RBAC、外部服务 |
| 0 | 容器镜像 | 拉取、版本标签、摘要 | 首期建议 | 固定版本部署 | API、镜像、网络、入口 |
| 0 | Helm/应用包 | 安装、升级、回滚 | 可选 Demo | 应用级交付 | API、镜像、RBAC、平台组件、外部服务 |
| 0 | 应用生命周期 | 启动、停止、回滚、快照 | 可选 Demo | ACP 应用管理 | API、RBAC、平台组件 |
| 0 | Registry 管理 | Registry 地址、认证、信任 | 平台运维 | 平台配置检查 | API、镜像、入口、RBAC、平台组件 |

## 3. 服务和网络

| 选择 | 功能 | 主要资源/操作 | 建议级别 | Demo 重点 | 依赖标签 |
|---:|---|---|---|---|---|
| 0 | ClusterIP Service | 集群内服务发现 | 首期建议 | 前端访问后端 | API、网络、入口 |
| 0 | NodePort Service | 节点端口访问 | 可选 Demo | 内网临时访问 | API、调度、网络、入口 |
| 0 | LoadBalancer Service | 负载均衡入口 | 可选 Demo | 稳定外部入口 | API、网络、入口、平台组件、外部服务 |
| 0 | Ingress | HTTP/HTTPS 路由 | 首期建议 | VPN 内访问 Web | API、入口、平台组件 |
| 0 | Gateway API/HTTPRoute | 网关和路由规则 | 可选 Demo | 新式流量入口 | API、入口、平台组件 |
| 0 | NetworkPolicy | 入站和出站控制 | 首期建议 | 允许与阻断流量 | API、网络 |
| 0 | DNS/服务发现 | Service DNS、跨命名空间访问 | 首期建议 | 服务互调 | API、网络、入口 |
| 0 | 网络附加接口 | Multus、额外网卡 | 平台运维 | 专用网络场景 | API、调度、网络、RBAC |
| 0 | VPC/Egress Gateway | 出站地址和网关 | 平台运维 | 固定出口场景 | API、网络、入口、RBAC |

## 4. 存储

| 选择 | 功能 | 主要资源/操作 | 建议级别 | Demo 重点 | 依赖标签 |
|---:|---|---|---|---|---|
| 0 | PVC | 申请和挂载持久卷 | 首期建议 | 写入后重启读取 | API、存储、平台组件 |
| 0 | StorageClass | 存储类选择和参数 | 首期建议 | 默认存储能力检查 | API、存储、RBAC、平台组件 |
| 0 | PV | 持久卷生命周期 | 可选 Demo | 绑定关系 | API、存储、RBAC |
| 0 | Volume Snapshot | 快照和恢复 | 可选 Demo | 数据保护验证 | API、存储、平台组件 |
| 0 | 应用备份恢复 | 备份、恢复、镜像同步 | 可选 Demo | 灾备演示 | API、镜像、存储、RBAC、平台组件、外部服务 |
| 0 | Ceph/TopoLVM | 存储后端管理 | 平台运维 | 集群基础设施 | API、调度、网络、存储、RBAC、平台组件 |

## 5. 扩缩容、调度和可靠性

| 选择 | 功能 | 主要资源/操作 | 建议级别 | Demo 重点 | 依赖标签 |
|---:|---|---|---|---|---|
| 0 | HPA | CPU/内存自动扩缩容 | 首期建议 | 压测触发扩容 | API、指标 |
| 0 | 资源请求与限制 | requests/limits | 首期建议 | 资源隔离 | API、调度 |
| 0 | Pod 自愈 | Pod 删除、容器重启 | 首期建议 | Deployment 自恢复 | API、调度 |
| 0 | PDB | 中断预算 | 可选 Demo | 滚动维护可用性 | API、调度 |
| 0 | NodeSelector | 指定节点标签 | 可选 Demo | 工作负载定向 | API、镜像、调度 |
| 0 | Taints/Tolerations | 节点污点和容忍 | 可选 Demo | 专用节点 | API、调度、RBAC |
| 0 | Affinity/Anti-affinity | 亲和和反亲和 | 可选 Demo | 副本分散 | API、调度 |
| 0 | 拓扑分布 | 区域或节点均衡 | 可选 Demo | 高可用调度 | API、调度 |
| 0 | 优先级和抢占 | PriorityClass | 可选 Demo | 资源紧张时调度 | API、调度、RBAC |

## 6. 安全与权限

| 选择 | 功能 | 主要资源/操作 | 建议级别 | Demo 重点 | 依赖标签 |
|---:|---|---|---|---|---|
| 0 | ServiceAccount | 工作负载身份 | 首期建议 | Pod 使用身份 | API、RBAC、安全 |
| 0 | Role/RoleBinding | 命名空间权限 | 首期建议 | 允许和拒绝访问 | API、RBAC |
| 0 | ClusterRole/ClusterRoleBinding | 集群级权限 | 可选 Demo | 管理员权限边界 | API、RBAC |
| 0 | 用户和项目 RBAC | 项目、集群、命名空间绑定 | 首期建议 | 客户权限模型 | API、RBAC |
| 0 | Pod 安全配置 | 安全上下文、Capabilities | 可选 Demo | 非 root 运行 | API、镜像、安全 |
| 0 | 镜像安全 | 镜像白名单、签名或扫描 | 可选 Demo | 发布准入 | API、镜像、安全 |
| 0 | NetworkPolicy | 网络隔离 | 首期建议 | 前后端访问控制 | API、网络 |
| 0 | 审计日志 | 用户操作和 API 审计 | 可选 Demo | 合规追踪 | API、存储、RBAC |

## 7. 可观测性和运维操作

| 选择 | 功能 | 主要资源/操作 | 建议级别 | Demo 重点 | 依赖标签 |
|---:|---|---|---|---|---|
| 0 | 容器日志 | 查看、筛选、聚合 | 首期建议 | 应用运行日志 | API、调度、RBAC |
| 0 | 资源事件 | 调度、拉取、探针事件 | 首期建议 | 故障定位 | API、RBAC |
| 0 | Pod/工作负载指标 | CPU、内存、重启次数 | 首期建议 | 资源状态 | API、指标、RBAC |
| 0 | 自定义指标 | 应用指标、Prometheus 指标 | 可选 Demo | 业务指标 | API、网络、指标、RBAC |
| 0 | 告警规则 | 阈值和状态告警 | 可选 Demo | 故障通知 | API、指标、平台组件、外部服务 |
| 0 | Dashboard | 图表和变量 | 可选 Demo | 客户展示 | API、指标、RBAC、平台组件 |
| 0 | Exec/Web Terminal | 容器内命令执行 | 可选 Demo | 运维排障 | API、网络、RBAC |
| 0 | 事件和日志 API | 自动采集和报告 | 首期建议 | 验收自动化 | API、RBAC、安全 |

## 8. 集群和平台管理

| 选择 | 功能 | 主要资源/操作 | 建议级别 | Demo 重点 | 依赖标签 |
|---:|---|---|---|---|---|
| 0 | 集群和节点 | 查看、注册、标签、污点 | 平台运维 | 环境盘点 | API、调度、RBAC |
| 0 | 命名空间和配额 | 创建、ResourceQuota、LimitRange | 可选 Demo | 租户隔离 | API、RBAC |
| 0 | Operator/扩展 | 安装、升级、状态 | 平台运维 | 扩展能力 | API、镜像、RBAC、平台组件 |
| 0 | CRD | 自定义资源管理 | 平台运维 | 产品扩展 | API、RBAC、平台组件 |
| 0 | 集群备份恢复 | etcd 或集群配置 | 平台运维 | 灾备方案 | API、存储、RBAC、平台组件、外部服务 |
| 0 | 平台升级 | 版本和组件升级 | 平台运维 | 生命周期管理 | API、镜像、RBAC、平台组件 |

## 依赖标签字典

| 标签 | 部署前要确认的内容 |
|---|---|
| API | Kubernetes/ACP API 版本、资源是否启用、目标项目和命名空间权限。 |
| 镜像 | Registry 地址、TLS 信任、镜像标签或摘要、架构匹配、ServiceAccount 或 imagePullSecret。 |
| 调度 | 节点 Ready 状态、CPU/内存余量、节点标签、污点与 toleration、Scheduler。 |
| 网络 | CNI、CoreDNS、Service/Endpoint、NetworkPolicy 执行能力、跨命名空间连通性。 |
| 入口 | NodePort 范围、LoadBalancer 控制器、IngressClass/GatewayClass、控制器监听范围、DNS、TLS Secret。 |
| 存储 | StorageClass、CSI Provisioner、PV/PVC、快照组件、存储后端、配额和访问模式。 |
| 指标 | metrics.k8s.io、ACP Monitoring、Prometheus/VictoriaMetrics、Adapter、Alertmanager 或 Dashboard 数据源。 |
| RBAC | ServiceAccount、Role/ClusterRole、RoleBinding、项目成员绑定和执行验证所需权限。 |
| 安全 | Pod 安全准入、安全上下文、镜像签名/扫描、准入策略、审计配置。 |
| 平台组件 | Operator、CRD、OLM、Velero、Application API、Snapshot Controller、版本包或对应控制器。 |
| 外部服务 | Chart 仓库、对象存储、通知渠道、云凭据、外部 Registry 或网络设备。 |
| 访问 | 培训电脑的 VPN、节点地址、端口、防火墙、Console 或 kubectl 访问权限。 |

## 首轮选择建议

建议先选择基础 Web、Deployment 自愈、ConfigMap/Secret、发布回滚、Job/CronJob、RBAC、NetworkPolicy、日志事件指标。StatefulSet/PVC 和 HPA 在目标环境依赖确认通过后再加入。

选择规则：先执行 `acp-demo list` 查看 Demo ID，在配置文件的 `demos.selected` 中保存默认选择，或用 `--demo id1,id2` 临时选择。资源默认单副本和小规格。

## 手动选择规则

编辑每个功能表最左侧的“选择”列：填写 `1` 表示纳入本次 Demo 规划，填写 `0` 表示暂不纳入。默认全部为 `0`。选择列只表达功能范围，不会自动绕过依赖检查；真正部署前仍需执行 `preflight`。当前自动化已实现的 Demo ID 仍需通过 `--demo` 或 `demos.selected` 指定。
