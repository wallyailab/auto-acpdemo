# ACP 4.4 安装基线、重装与页面验收

适用于传统 OS 的 4.4 系列 Core Package 安装。本文是 4.4 系列本地基线；正常安装读取本地系列契约，不重新访问网页。已于 2026-12-11 建立文档基线。换系列、包结构变化、契约标记过期或本文未覆盖的能力，才核对对应版本文档并更新系列契约。

## 官方依据

- [下载与必需匹配扩展](https://docs.alauda.cn/container_platform/4.4/install/prepare/download.html#required-aligned-extensions)
- [安装顺序](https://docs.alauda.cn/container_platform/4.4/install/installing.html)
- [安装验收](https://docs.alauda.cn/container_platform/4.4/install/validation.html)
- [故障排查及安装器清理](https://docs.alauda.cn/container_platform/4.4/install/troubleshooting.html)
- [安装后按场景选择任务](https://docs.alauda.cn/container_platform/4.4/install/next_steps.html)

本地契约：`tools/acp-deploy-cli/series/4.4/contract.yaml`。4.4.1、4.4.2 等补丁版本共享本文和该契约；包版本不共享。

## 必需包与可选功能的边界

Core Package 与 Aligned Extensions 分开交付。“插件无”表示不装普通可选功能，不表示省略下表。Core 自带的 `plugins/` 文件也不能删除；它们可能是内核组件或预置制品，存在包文件不等于已创建对应 Operator 实例。

| 官方应用名 | 包/component 名 |
|---|---|
| Web Console | console |
| Web Console Central | console-central |
| Marketplace Web Console | console-marketplace |
| Application Catalog，旧名 Helm Application Catalog | application-catalog |
| Observability Essentials | aiops-base |
| Essentials | container-platform |
| Cluster Essentials | acp-business |
| GatewayAPI Plugin | gatewayapi-plugin |

准确版本必须同时满足目标 Core 的 `res/product.yaml` 和该完整版本的 AC 下载清单。不得用同系列 latest 替代。`series/4.4/contract.yaml` 记录 4.4 系列安装契约，`profiles/acp/4.4.yaml` 记录版本差异；两者都不保存可跨补丁复用的具体包版本。4.4.1 使用 `references/acp-4.4.1-package-manifest.txt`；4.4.2 必须提供 `references/acp-4.4.2-package-manifest.txt`、`acp-4.4.2-download.txt` 或显式清单路径。缺少清单时立即失败，正常流程不访问在线文档补包。

不自动加入 Product Docs、中文语言包、Web CLI、Prometheus、VictoriaMetrics、日志存储、NFS、DevOps、AI 或数据服务。文档将 Product Docs 列为安装后建议项，不能把建议误写成基础安装门禁。Gateway API 基础包不代表自动创建 Envoy Gateway、MetalLB 地址池或 Demo；这些仍由用户所选能力触发。

## 正确顺序

1. 使用用户选定的场景、完整版本、同一 CPU 架构和拓扑；已有机器只做检查，不调用云创建。确认 SSH、OS/内核、磁盘、DNS、时间、APT/YUM 可达性。文档列出的 Ubuntu 22.04 LTS 基准内核为 `5.15.0-56-generic`；其它补丁级别要记录实测值与支持边界。
2. 下载精确 Core 包到 Global 首个控制节点，解压到本次独立目录。所有节点执行 Core `res/init.sh` 预处理，等待重启和 SSH 恢复。APT 源失败先验证 DNS/路由；需要改镜像源时备份原文件，不能不断重试同一个不可达源。
3. 在 `setup.sh` 前执行 `package-resolver/bootstrap_packages.py`。它读取 Core 的产品清单，校验目标版本与架构，从用户清单选出上表 8 个精确包，解析内网唯一对象，由 Global 节点直接下载到 `<setupDir>/plugins/`，校验 tar 完整性，记录 SHA256。已有有效缓存可复用。
4. 8 项全部准备完成才允许 `cd <setupDir> && bash setup.sh`。内置 Registry 使用普通 setup；外部 Registry 按官方文档先准备完整 payload 和匹配账号。不要使用 `--skip-check-artifacts` 绕过缺包。
5. 使用已有 `platform_install.py` 生成和提交 `/api/config`，等待 `/api/progress` 顶层 Success。自动化调用 API 只是替代 Web 表单，不改变先准备包再启动安装器的顺序。不要重复提交进行中的安装。
6. installer 根据 Core 和已准备的匹配包部署基础平台。新装时不要再走一次部署后 `violet push + 手建 ModuleInfo` 补基础包。旧环境修复确实缺失的制品时才使用该恢复方式。
7. 自动检查：准确节点数/地址且全部 Ready；ClusterModule/global Completed/Healthy；8 个 ModuleInfo 在准确版本 Running；AppRelease 健康且无 Failed chart；系统 Pod Running 且 Ready 或 Succeeded；Console GET 能跟随登录跳转得到 2xx；平台 Registry 来源一致。可选 catalog 中无关的 Absent 不构成失败。
8. 真正登录验证：输入已有管理员凭据，确认 Portal、ACP、管理视图、Global 节点/集群页面与 Marketplace 可用。不要用只有 HTML 的 200 代替前端可用性；排查 `Out of Service` 和接口 5xx/权限异常。浏览器证书拦截或首次改密等需人工接管时记录尚未完成，不能宣布通过。
9. 基础验收通过后，只为用户选择的 Demo/能力解析依赖、内网下载、violet 上传、安装实例与验证。所有 Demo 使用同一项目/命名空间；单节点 Global-only 的 Demo 目标是 Global。无需安装或登录 `ac`，除非用户明确选择依赖它的模式。

## 执行与运行产物

从 `tools/acp-deploy-cli/` 调用现有 Job Manager；长任务在后台执行，用户要求端到端验证时持续跟进到验收或明确阻塞，不以 Worker 已启动代替完成。

```bash
python3 global-orchestrator/global_orchestrator.py --values global-orchestrator/values/values-<runId>.yaml --step plan-only
python3 deployment-job/deployment_job_manager.py start --values global-orchestrator/values/values-<runId>.yaml --run-id <runId> --yes
```

每个运行必须使用独立 `global-orchestrator/state/<runId>/` 作为 state 的父目录，因为下游 `platform-install-result.json` 和 `bootstrap-packages.json` 写在该目录。旧运行结果不能作为新安装成功证据。`acCli.enabled=false`、`globalExtensions.enabled=false` 不影响安装器前置的 8 包准备。

单独检查/准备安装包：

```bash
python3 package-resolver/bootstrap_packages.py --values global-orchestrator/values/values-<runId>.yaml --output global-orchestrator/state/<runId>/bootstrap-packages.json
# 去掉 --yes 只读 Core 并解析包；加 --yes 才实际下载到远端 plugins/。
python3 package-resolver/bootstrap_packages.py --values global-orchestrator/values/values-<runId>.yaml --output global-orchestrator/state/<runId>/bootstrap-packages.json --yes
```

## 页面慢的分层诊断

- 分别测浏览器资源、终端经 VPN、节点本机同一 URL。区分 TTFB、正文下载、JS 执行和 API 等待。保存测量路径、缓存状态与时间；不能把 Kubernetes `watch=true` 的正常长连接计为慢接口。
- 查询 CPU/内存/磁盘与 Pod Ready，再看服务与 Ingress 上游。节点内很快、VPN 路径慢时检查 RTT、TCP 重传/乱序/拥塞窗口和实际吞吐，不能凭 ping 无丢包排除 TCP 问题。
- `Cache-Control: no-cache` 允许缓存但要求重新验证，不等于完全禁用缓存。用 Last-Modified/If-Modified-Since 验证 304；不要盲目改登录或 API 的缓存策略。
- 自签名证书可能阻止 Service Worker；这与服务器 502、账号密码错误和 VPN 吞吐是不同问题。不能绕过浏览器安全警告来制造验收通过。
- 确认 JS/CSS 缺压缩且对传输量有明显影响时，可在本次 values 设置 `global.ingress.staticCompression.enabled: true`。`configure-console` 备份并通过 ALB2 支持的 ConfigMap 开启静态文本 gzip；保留 HTTP/2 和现有鉴权/缓存策略。不要把某一环境的 HTTP/2、MTU、BBR 或全局 sysctl 调整写成通用安装默认值。
- 修复后至少记录一次首次访问和 3 次正常刷新/页面切换的可用时间、非 watch API 耗时与错误。用户未给 SLA 时，以首页可交互及关键操作实际完成为准，报告具体秒数和仍存在的慢请求，不自行宣称“正常”。

### 仅在证据支持时处理高重传链路

2026-12-11 的一条 VPN 路径在压缩后仍很慢。独立 Registry 的 3MB Range 下载也复现了卡顿，排除了仅由前端/API 导致的解释。通过服务端 `ss -ti` 确认客户端实际 NAT 地址、RTT、重传和算法后，做同一对象的交替测试：CUBIC 两次 20 秒超时，BBR 三次约 7–9.5 秒完成，且 `ss` 显示实际 BBR 连接。此证据只适用于当时路径。

类似现象可使用系统自带模块与单目标路由做可回滚对照，依据为 [ip-route 的 congctl 路由选项](https://man7.org/linux/man-pages/man8/ip-route.8.html)。实际 peer/gateway/device 必须从当前连接与路由观测取得，不照抄历史 IP；发现已有该目标的专用路由时，先保存并保留它，不覆盖。

```bash
# 先记录当前路由与默认算法，再确认系统自带 tcp_bbr 模块可用。
ip route get <actual-vpn-peer>
ip route show exact <actual-vpn-peer>/32
sysctl net.ipv4.tcp_congestion_control
modinfo tcp_bbr
modprobe tcp_bbr
# 只在专用 host route 原先不存在时测试；不修改默认全局拥塞算法。
ip route add <actual-vpn-peer>/32 via <observed-gateway> dev <observed-device> congctl bbr
# 新建测试连接，用 ss -ti 核对 bbr；按相同大小/相同路径复测正文与真实页面。
# 无稳定改善或测试失败时恢复：
ip route del <actual-vpn-peer>/32
```

该路由默认只在当前启动周期内生效。确有改善才保留并报告作用范围、回滚方法和重启后失效；不把 BBR 写成所有 ACP 安装的默认要求，不用吞吐优化掩盖丢包、乱序或 VPN 基础设施问题。不能证明改善时继续排查链路，不能宣布访问正常。

## 已授权重装的处理

只有用户明确要求重装/清空时才销毁现有集群。先核对节点 IP、当前运行归属、无需保留的业务与重建参数；保留脱敏状态/版本/错误证据和包缓存。使用该目标 Core 自带的 `cleanup.sh -y` 清理本次专用节点并等待重启。该脚本会清空 Kubernetes、容器数据、网络规则和本机 ACP 数据，不能对共享生产节点执行。普通安装失败的自动恢复不得擅自执行它。

保留云主机和 SSH 授权，使用新 runId、独立解压目录与独立 state 重新执行完整流程，不能复用上一次 Success。重装后重复同一浏览器登录与速度测试；如果网络路径仍达不到要求，明确区分部署修复与网络阻塞，继续调查，不能靠安装可选插件或缓存预热掩盖问题。
