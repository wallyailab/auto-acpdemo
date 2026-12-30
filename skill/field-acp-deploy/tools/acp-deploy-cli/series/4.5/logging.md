# ACP 4.5.1 单节点 ClickHouse 日志 PoC

发布包不含日志 Quickstart 安装包。只有在私有运行目录另行放入匹配的官方包后，4.4.1、4.4.2 和 4.5.1 的容器场景才会自动安装日志。4.5.2 不启用日志。

## 运行离线验证

从 acp-deploy-cli 目录执行以下命令。需要 Python 3.9+、PyYAML、Bash、envsubst、sha256sum 和常用 Unix 工具。

```sh
python3 -B series/4.5/simulate_logging.py
```

只运行 4.5.1 日志用例。模拟任务、镜像仓库、下载、推送、SSH、kubectl 和查询响应。使用随附的官方 Quickstart 包，在临时目录执行原版 install.sh、check.sh，核对渲染结果。离线通过只能证明脚本在这些输入下的处理逻辑。实际部署需内网仓库已备齐清单中的包。集群卷绑定、真实推送、采集和平台检索仍需现场验证。

## 版本和下载来源

从 [ACP 4.5 日志入口](https://docs.alauda.cn/container_platform/4.5/observability/log/intro.html) 进入 Logging Service 4.4。[单节点 Quickstart](https://docs.alauda.io/logging-service/4.4/install/fast-install-ck-single.html) 适用于 ACP 4.5。平台版本、组件版本和脚本版本分别核对。

[4.5.1 清单](../../../../references/acp-4.5.1-package-manifest.txt) 的五个 amd64 安装包锁定在 [logging-4.5.1.yaml](logging-4.5.1.yaml)。不读取 4.4 的平台清单。4.5.1 没有 log-quickstart 条目，随脚本附带[官方单节点包](https://docs.alauda.io/logging-service/4.4/alauda-log-quickstart-v4.4.0.tgz)，验证 SHA-256 和 files/ck-single 目录后使用。

**兼容性限制**　清单指定 ClickHouse Operator stable v4.5.2。官方单节点文档仅验证 v4.3.x 和 v4.4.0（含热修复），建议 4.5 及以上版本先向日志团队确认。这里限定为 4.5.1 Global Demo 本地盘兼容性试验，禁止自动换版本。

## 内网安装包来源

五个安装包只从 `https://packages.invalid/` 的 `example-bucket` 仓库解析。允许仓库将文件请求重定向一次至自己的 `object-public.invalid` 同路径对象。目录查询不接受重定向。只复用本任务中来源为 mirror、文件名和 SHA-256 都一致的缓存。不会读取浏览器、门户链接、下载目录或其他任务的包。

ClickHouse Operator 的精确对象路径为 `example-bucket/clickhouse-operator/v4.5/clickhouse-operator.stable.amd64.v4.5.2.tgz`，SHA-256 固定为 `fbc09fc67235696a0fadec192083d3eae5aefe5351bc95dbf7df7201b20894e0`。禁止改名、重打包或使用 v4.5.1 代替。需要补包时，将原始 tgz 放入该路径，再重试原任务。

日志任务会在 prefetch.json 或 push.json 的 failedArchives 列出本轮未能准备的全部文件名。检查错误以区分缺包、网络故障和摘要冲突。任何物料准备失败都会阻止整批日志推送。随包的 Quickstart 仅从本地读取并校验，不从外网补取。

## 默认任务中的日志步骤

1. 新建含容器的 4.5.1 Demo 自动启用日志。已有任务保留原配置。Global 安装期间并行预取，验收通过后日志分支与 Prometheus 并行，不等待动态存储。只准备包可设置 `loggingPackages: true`，关闭日志用 `loggingDeploy: false`。
2. ClickHouse 在首批与其他日志包并行预取，共用任务的 4 个准备名额。若预取失败，推送阶段再核对缺项和缓存。
3. Global 验收后，检查独立仓库实例、认证、/cpaas/registry 挂载和剩余空间。所有缺失物料及脚本准备齐全后才并行推送，ClickHouse 优先入队，共用任务的 2 个推送名额。重试只补缺失项。查看日志目录的 prefetch.json 和 push.json。
4. 选一台 Worker，在 /cpaas/logging 下用 acp-log-local 创建四个本地卷，容量为 2、6、2、10 GiB。首次至少需 28 GiB 可用空间，含 8 GiB 余量。目录卷没有硬配额，不格式化磁盘。
5. 安装 log-api，运行 ck-single，检查 Operator 和 PlatformLogForward，转发到 ClickHouse 且 Ready 后才安装 logagent。运行 check.sh，检查四卷、插件版本和采集 Pod 就绪状态。logging-acceptance.json 的 scope 为 components，仅代表组件检查。真实日志回查还需核对唯一消息、命名空间和来源 Pod。
