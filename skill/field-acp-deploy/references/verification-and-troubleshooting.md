# Verification and Troubleshooting

## 不要误判 installer progress

不要用 response message 中是否包含 `Success` 判断安装完成。installer progress 中可能出现：

```text
1.Initialize Kubernetes configuration [Success]
```

但顶层 `status` 仍然是 `Doing`。只有顶层 JSON `status == Success` 才能认为 installer progress 成功。

## 默认完成校验

Global 完成必须同时满足 installer `/api/progress` 顶层 `status == Success`、所有节点 Ready、Global ClusterModule 健康，以及 Console 根 URL 实际可达。Pod JSON 解析异常可以只作为诊断告警，但 Console 返回 502、连接拒绝或没有有效 Ingress 上游必须判定部署未完成。优先使用通用只读检查 CLI，不要临时生成一次性 Python / shell 检查脚本：

```bash
python3 tools/acp-deploy-cli/acp-verify/acp_verify.py global \
  --ssh-host <global-ip> \
  --installer-endpoint http://<global-ip>:8080 \
  --console-url https://<global-ip> \
  --state-file tools/acp-deploy-cli/acp-verify/state/global-verify-state.json \
  --result-file tools/acp-deploy-cli/acp-verify/state/global-verify-result.json

python3 tools/acp-deploy-cli/acp-verify/acp_verify.py console \
  --console-url https://<global-ip> \
  --state-file tools/acp-deploy-cli/acp-verify/state/<runId>-console.json \
  --result-file tools/acp-deploy-cli/acp-verify/state/<runId>-console-result.json
```

完整检查以 [ACP 4.4 安装基线](acp-4.4-installation.md) 为准。节点、ModuleInfo、AppRelease、Pod 和 Console 均是完成门禁。自动校验使用解析后的结构化数据；不能把日志脱敏处理后的字符串当作原始 JSON 解析。`no-cache`、Service Worker 和 VPN 慢的排障也见该基线。

检查命令：

```bash
kubectl get nodes -o wide
kubectl get clustermodule global
kubectl get moduleinfo -A -l cpaas.io/cluster-name=global
kubectl get apprelease -A
kubectl get pods -A
curl -k -L --fail https://<global-ip> -o /dev/null
```

只有目标版本的 8 个必需项及用户选择的能力才要求安装。不要要求 ProductBase 中所有可选 catalog 项都 Ready。Marketplace 属于动态前端插件，不使用猜测的 `/console-marketplace/` 路径验收。

installer 完成后 8080 退出是正常情况，但只能回读当前 run、endpoint 与 generated values 匹配的 Complete/Success 记录；实时 Failed 优先，不能被历史成功覆盖。该回退不豁免集群与页面验收。`ac` session/token 只对用户显式启用的模式检查。

## 单 HAProxy 验证

天翼云单 HAProxy 场景先在 HAProxy 节点执行：

```bash
systemctl is-active haproxy
ss -lntp | grep haproxy
haproxy -c -f /etc/haproxy/haproxy.cfg
```

分别验证两个入口地址，不能只检查一个 `6443`：

```bash
for port in 443 6443 11443; do nc -zv <global-listen-address> "$port"; done
for port in 6443 11780 11781; do nc -zv <workload-listen-address> "$port"; done
```

确认 Global `443/6443/11443`、Workload `6443` 以及实际监听 11780/11781 的 backend 节点均正确，两个 `6443` listener 地址不同，且配置没有未替换占位符或已释放环境地址。后端异常时先检查节点端口连通性和 HAProxy 日志，不要重复提交 ACP installer 配置。配置变更前备份 `/etc/haproxy/haproxy.cfg`，reload 失败时恢复备份并再次校验/reload。单 HAProxy 故障会同时影响两个入口。

### 6. 业务 / Workload / Region 集群

创建业务集群后，在 Global 集群执行：

```bash
kubectl -n cpaas-system get clusters.cluster.x-k8s.io <workload-name> -o wide
kubectl -n cpaas-system get userprovisionedclusters.infrastructure.cluster.x-k8s.io <workload-name> -o yaml
kubectl -n cpaas-system get userprovisionedmachinepools.infrastructure.cluster.x-k8s.io <workload-name>-pool-master -o yaml
```

要求 CAPI `Cluster` Ready；如果配置了 worker，还要检查 `<workload-name>-pool-worker`。使用 `ac` backend 时，可在 Global 节点先执行 `ac config use-session apitest && ac config use-cluster global`，再用同样的 `ac get ...` 查询。

### 7. Cluster Plugin / Operator

安装 Cluster Plugin 后，在 Global 集群执行：

```bash
kubectl --kubeconfig <global-kubeconfig> get moduleinfo \
  -l cpaas.io/cluster-name=<target>,cpaas.io/module-name=<plugin>,cpaas.io/module-type=plugin \
  -o yaml
```

安装 Operator 后，在目标集群执行（如使用 `backend: ac`，先在 Global 节点 `ac config use-cluster <target>`）：

```bash
kubectl --kubeconfig <target-kubeconfig> -n <namespace> get subscription <subscription-name> -o yaml
kubectl --kubeconfig <target-kubeconfig> -n <namespace> get installplan
kubectl --kubeconfig <target-kubeconfig> -n <namespace> get csv
kubectl --kubeconfig <target-kubeconfig> -n <namespace> get pods
```

要求：

- Cluster Plugin `ModuleInfo` 能按 label 查询到，版本匹配，Ready/Installed/Completed/Available condition 为 True；
- Operator `Subscription` 能解析到 CSV；
- Manual InstallPlan 已审批并 `Complete`；
- CSV `PHASE` 为 `Succeeded`；
- 如启用 pod 验证，operator pod Running 且容器 Ready。

### 8. NFS CSI / StorageClass

安装 NFS CSI 插件后，需要同时确认 driver、StorageClass 和 NFS server/export：

```bash
kubectl --kubeconfig <target-kubeconfig> get csidriver nfs.csi.k8s.io
kubectl --kubeconfig <target-kubeconfig> get storageclass <nfs-storageclass-name> -o yaml
kubectl --kubeconfig <target-kubeconfig> get pods -A | grep -i nfs
```

要求：

- `nfs` Cluster Plugin 的 ModuleInfo Ready；
- 目标集群存在 `CSIDriver/nfs.csi.k8s.io`；
- 存在可用的 `StorageClass`，provisioner 为 `nfs.csi.k8s.io`；
- NFS server/export 已在可达机器上准备好，例如 `<nfs-server-ip>:/nfs_data/int`；
- 如果后续要跑 Ares API 自动化测试，`acp-test` values 中的 `NFS_SERVER_IP` / `NFS_SERVER_PATH` 必须和这里一致。

`cluster-extensions` values 应维护同一组前置参数：

```yaml
storage:
  nfs:
    enabled: true
    targetCluster: workload-1
    server:
      mode: existing
      address: <nfs-server-ip>
      path: /nfs_data/int
    storageClass:
      create: true
      name: nfs-csi
      provisioner: nfs.csi.k8s.io
    preflight:
      required: true
      blockReady: false
      verifyDriver: true
      verifyStorageClass: true
```

`required=true` 表示 NFS 参数必须完整；driver / StorageClass 查询失败默认只作为 `storagePreflight/nfs` warning 输出，不阻塞插件 Ready。只有显式设置 `blockReady=true` 时，NFS 存储前置检查失败才会让 `wait/verify` 判定未 Ready。

### 9. 平台 API 自动化测试

Ares 自动化测试运行后，优先用固定工具命令查询，不要临时生成脚本：

```bash
python3 tools/acp-deploy-cli/acp-test/acp_test.py --values tools/acp-deploy-cli/acp-test/values/values-<run-name>-<runId>.yaml --step status
python3 tools/acp-deploy-cli/acp-test/acp_test.py --values tools/acp-deploy-cli/acp-test/values/values-<run-name>-<runId>.yaml --step logs --tail 200
python3 tools/acp-deploy-cli/acp-test/acp_test.py --values tools/acp-deploy-cli/acp-test/values/values-<run-name>-<runId>.yaml --step verify
python3 tools/acp-deploy-cli/acp-test/acp_test.py --values tools/acp-deploy-cli/acp-test/values/values-<run-name>-<runId>.yaml --step report
```

要求：

- Ares 容器已经退出；
- 报告目录存在，并能找到 `allure-report/`；
- `verify.acceptNonZeroExitCodeWithCompleteReport=true` 时，容器退出码非 0 但报告完整生成，仍继续导出报告；
- `verify.treatAllureFailuresAsReportResult=true` 时，Allure failed/broken 作为报告结果记录，不触发自动重跑；
- `RESULT_JSON` 和 state/result 不包含平台密码、token、registry 凭据或节点密码。

### ctyun installer/core 包未找到

默认下载只读取 ctyun 文件浏览器的目录 HTML，不读取 tar 包体。根据 ACP 完整版本 `v4.3.1`，必须检查 `acp/v4.3/` 中是否存在唯一的 `installer-core-v4.3.1-x86.tar`；大版本包、其它 patch、`hicampus`/`test-*` 变体和 `.checksum` 都不会被自动选择。下载入口只追加 `?download=1`，服务端 302 生成的临时签名 URL 不应出现在 state、日志或回复中。

## 常见问题

### SSH 在 init.sh 后断开

`bash /tmp/init.sh --update-cmdline` 可能触发节点重启，SSH 输出包含以下内容时不一定是失败：

- `Connection closed by remote host`
- `Connection reset by peer`
- `Broken pipe`
- `client_loop: send disconnect`

处理方式：等待节点恢复 SSH，然后检查 uptime、GRUB、DNS 和后续状态。

### 重复 GRUB_CMDLINE_LINUX

初始化前要检查未注释的 active 行数量：

```bash
grep -n -E '^[[:space:]]*GRUB_CMDLINE_LINUX=' /etc/default/grub || true
```

如果多于一条，先备份，再保留最后一条。不要在没备份时直接覆盖整个文件。

### resolv.conf 被锁

工具默认写入 nameserver 并 `chattr +i /etc/resolv.conf`。如果后续要调整 DNS，先确认这是用户期望，再执行 `chattr -i`。

### setup.sh 启动方式错误

正确方式：

```bash
cd /root/installer && bash setup.sh
```

不要写成：

```bash
bash installer/setup.sh
bash /root/installer/setup.sh
```

### Global 创建重复提交

如果 `install-global --yes` 后超时或状态不明，不要立即再次 POST `/api/config`。先查看：

- `/api/progress` 顶层 status；
- installer 日志和 state/result；
- 如需附加排障，再查看 Kubernetes node/pod 状态和 `clustermodule/global`。

确认 installer 支持重入或已失败后，再决定是否重新提交。

### 先读 state/result 再重试

失败后优先读取对应工具的 state/result 文件：

- `global-orchestrator/state/*-state.json`：编排阶段、子命令 returnCode、stdout/stderr tail；
- `platform-install-state.json`：POST `/api/config` 和最后一次 `/api/progress`；
- `node-init-state.json`：每个节点的 copy/init/grub/resolv 步骤；
- `workload-cluster/state/*-state.json`：render/dry-run/apply/wait/verify 和最后一次资源观测；
- `cluster-extensions/state/*-state.json`：扩展包 push、manifest apply、wait/verify 和 ModuleInfo/Subscription 观测；
- `acp-test/state/*-state.json`：镜像同步、Ares env、容器名称、报告目录、退出码和最后一次日志/状态观测；
- `acp-verify/state/*`：通用只读检查结果。

不要把失败状态不明时的重复 POST / apply 当成默认恢复动作。

### 版本选择为 latest

`platform-installer` 可以从 registry 解析 latest Kubernetes/containerd 版本。dry-run 时检查解析结果是否符合当前 ACP 安装包预期；如果不确定，改为显式版本。

### violet 不可用或扩展包路径错误

`cluster-extensions` 默认在 Global 节点执行 `/usr/bin/violet`。如果 push 阶段失败，先检查：

```bash
ssh root@<global-ip> 'test -x /usr/bin/violet && /usr/bin/violet --help >/dev/null'
ssh root@<global-ip> 'test -r /root/acp-extensions/<package>.tgz'
```

如果缺少 `/usr/bin/violet`，`push/all --yes` 会按 values 中的 `violet.install.url` 自动下载安装。精确 `packagePath` 不可用且显式允许 Marketplace 回退时，才在 Global 节点执行 `violet ac login → violet ac packages → violet ac download-app`，随后 `violet push`。如果未启用自动下载，则需要先把 Marketplace 下载的 `.tgz` 放到 Global 节点的 `violet.workingDirectory`。

### Cluster Plugin 没有安装到目标集群

确认 `ModuleInfo` 是在 Global 集群创建的，并且 label 正确：

```bash
kubectl --kubeconfig <global-kubeconfig> get moduleinfo --show-labels
```

重点检查：

- `cpaas.io/cluster-name` 是否是目标集群名；
- `cpaas.io/module-name` 是否和 `ModulePlugin` 名称一致；
- `spec.version` 是否存在于对应 `ModuleConfig`；
- 扩展包是否已经通过 `violet push` 上传。

### Operator Subscription 没有生成 CSV

在目标集群检查：

```bash
kubectl --kubeconfig <target-kubeconfig> get packagemanifest <operator-name> -o yaml
kubectl --kubeconfig <target-kubeconfig> -n <namespace> get subscription <subscription-name> -o yaml
```

常见原因：

- operator 包没有用 `violet push --clusters <target-cluster>` 推送到目标集群；
- `source` / `sourceNamespace` 错误；
- `channel` 或 `startingCSV` 不存在；
- Manual InstallPlan 未审批。

### Operator Pod 拉镜像失败或 CrashLoop

检查目标集群：

```bash
kubectl --kubeconfig <target-kubeconfig> -n <namespace> get pods
kubectl --kubeconfig <target-kubeconfig> -n <namespace> describe pod <pod-name>
```

重点看 image pull、registry 凭据、节点网络和事件。

### Ares 镜像同步失败

`acp-test --step sync-images` 默认通过 SSH 在 Global master 上执行 `skopeo`：从无需认证的 `mirror.invalid` 拉取，再带目标凭据推送到当前平台 `11443` registry。目标 registry 默认启用 `registry.destination.fromGlobalSecret`，从当前 Global 的 `cpaas-system/registry-admin` Secret 读取用户名和密码。

如果源仓库返回 x509 证书错误，不要默认改命令；在 values 中显式配置后重试：

```yaml
registry:
  source:
    tlsVerify: false
```

```bash
python3 tools/acp-deploy-cli/acp-test/acp_test.py --values tools/acp-deploy-cli/acp-test/values/values-<run-name>-<runId>.yaml --step sync-images --yes
```

如果目标 `11443` registry 明确无需认证，才设置 `registry.destination.noAuth=true`。不要把 registry 密码写入 values 或回复。

### Ares 容器运行后没有报告

先看固定状态和日志：

```bash
python3 tools/acp-deploy-cli/acp-test/acp_test.py --values tools/acp-deploy-cli/acp-test/values/values-<run-name>-<runId>.yaml --step status
python3 tools/acp-deploy-cli/acp-test/acp_test.py --values tools/acp-deploy-cli/acp-test/values/values-<run-name>-<runId>.yaml --step logs --tail 300
```

常见原因：

- `API_URL` 不可达或平台账号/token 错误；
- `REGION_NAME` 不存在或业务集群未 Ready；
- `VM_IPS`、`VM_USERNAME`、`VM_PASSWORD` / `VM_KEY` 不正确；
- `IMAGE` 指向的测试镜像未同步到 Global registry；
- Ares 容器退出码非 0 且未生成完整报告；如果 `allure-report` 已生成，应先执行 `report` 导出当前报告。
