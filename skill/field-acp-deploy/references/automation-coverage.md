# 4.4.2 默认容器 Demo 自动化清单

范围为 quick-create-democluster、Kylin V11、Global 与五个默认应用。路径相对 tools/acp-deploy-cli。按[快速部署](quick-start.md)操作。验收范围按本次实际结果报告，不能把其他操作系统或历史环境的通过记录算进来。

## 程序执行与动态产物

| 环节 | 固定实现 | 每次动态产生或读取 |
|---|---|---|
| 方案和依赖 | demo-kit/quick_demo.py plan、series/4.4、acp_deploy_common/scenario_policy.py、demo-kit/package_guard.py | 版本、架构、机器规格、静态配额计算、应用清单、spec.yaml |
| 任务启动 | deployment-job/deployment_job_manager.py start | 任务快照、进程、日志、状态。外层命令负责 runId、提交目录和 default-demo.enabled |
| 开机 | scenario-workflow/scenario_workflow.py → instance-manager/ctyun_instance_manager.py | 分组订单、实例 ID、IP、网卡、归属台账、未完成标记 |
| 网络 | demo-kit/container/global-demo.py、instance-manager | VIP 预约、HAVIP 创建和绑定、reservation.json、关联记录 |
| 安装准备 | scenario-workflow、global-orchestrator、package-resolver | global-values、node-init、platform-install、扩展 YAML、管理员访问文件。保留在本机 |
| 初始化 | node-initializer/node_init.py 和安装包 installer/res/init.sh | 提取和传输 init.sh，按节点运行依赖、GRUB、根盘和初始化命令。Global 编排检查 SSH 恢复并修复 DNS |
| 平台 | global-orchestrator、platform-installer、acp-verify | 安装器配置、安装与验收结果、控制台地址 |
| 资源与扩展 | demo-kit/demo_resources.py、package_guard.py、cluster-extensions/cluster_extensions.py | GitHub 锁定资源、内网包、平台已装版本、按需生成 values 和安装记录 |
| 应用 | demo-kit/container/quick_demo.py、demo-plan.py、容器 Skill | plan.yaml、env.yaml、项目、命名空间、应用及组件清单，随本次集群渲染 |
| 存储、监控、网络 | demo-kit/container/global-demo.py、storage.py、templates、series/4.4/prometheus.yaml | 设备、容量、放置节点、StorageCluster、TopoLVM、PVC、地址池、Gateway、HTTPRoute |
| 验收 | 容器 Skill、demo-kit/container/quick_demo.py、global-demo.py | 组件归属、读写和重建、HPA 指标、外部 HTTP、依赖结果、acceptance.json |
| 跟踪与回收 | status --wait-report、resume、retry、instance-manager release | 进度、计时、精确实例 ID、关联 HAVIP、关机和释放轮询、台账更新 |

## 仍需操作者或对话代理完成

1. 选择场景、版本、模块和目标，判断是否复用任务。默认命令块仍要生成任务号、创建目录、重定向 spec 并写启用标记。自选功能需填写选择表，非标准拓扑、已有集群及自定义访问入口需提供对应配置。
2. 准备 VPN、Relay 凭据、受信身份或同账号台账路径、SSH 密钥对、GitHub 匿名网络访问和本机依赖。脚本不能代办授权。缺身份时 list 应停止。不要自动搜索并信任任意旧台账。
3. 核对实时剩余配额和账号范围。check_quota 核算申请量，list 按身份过滤实例，零匹配不能证明没有其他云资源占用。手工复核预览和 spec 的镜像、网络可达性及密钥匹配。
4. 按时发对话进度、首次控制台链接和最终交付。任务状态可自动读取，提交前计时、跨重试补记和对话发送仍需外层处理。
5. 打开 Local Storage 页面检查节点、容量及未安装提示。storage.console_ready 检查页面依赖的资源，未验证浏览器渲染。客户网络、VPN 和额外要求的页面交互需另外核实。
6. 处理未识别故障、部分订单、归属冲突、已有卷、同名对象、权限和版本差异。先查现场，必要时编写只读诊断命令或修复脚本。确认原进程退出后按原任务恢复。不要通过重复 start 排障。
7. 用户明确要求中止回收时，核对进程组、任务号、归属和完整实例列表。当前无统一 cancel 命令，需停止对应进程、从专属台账提取 ID，再调用 release --wait --yes 并核对云端。停止进程后部署状态可能为 unknown，回收看资源台账。清理共享对象另行授权。

## 文档和网络

标准 4.4.2 路径不需要临时查在线安装文档。GitHub、内网包站、Relay、SSH、ACP API 和 Gateway 仍需连通，节点依赖缺失时可能访问系统软件源。新补丁缺少索引或清单、安装接口或依赖变更、新组件缺模板、文档与现场冲突时，查目标版本官方安装说明、下载清单及 Core product.yaml，再更新索引、版本约束、模板和测试。不得套用相邻补丁。

完整 DevOps 走独立 quick-create-acp 及 workload-1，按 demo-kit/devops/README.md 执行。自选扩展和业务集群须另核对目标与 values。Service Mesh、AI 仅提供规划。
