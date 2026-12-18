# node-initializer

`node-initializer` 用于执行 ACP 安装前的节点初始化动作。

它会：

1. 在 Agent 机器上检查/安装下载、解压和镜像同步依赖命令，默认确保 `wget`、`tar` 和 `skopeo` 存在；在目标节点上检查/安装全节点初始化依赖命令，默认确保 `iptables` 和 `tar` 存在；
2. 在每个目标节点初始化前检测操作系统；Kylin 系列默认先定位 `runc` 命令并查询实际包归属：如果是 RPM/DEB 包则卸载，如果没有包归属则按独立二进制清理；非 Kylin 节点自动跳过；
3. 在 Agent 机器上按安装包路径解压 ACP 安装包；
3. 从解压后的 `installer/res/init.sh` 读取初始化脚本；
4. 复制 `init.sh` 到目标节点；
5. 检查 `/etc/default/grub` 中未注释的 `GRUB_CMDLINE_LINUX=` 行；
6. 如有多条 active 行，备份 grub 并保留最后一条；
7. 写入 `/etc/resolv.conf` 前先执行 `chattr -i` 清除镜像预置的 immutable 属性，覆盖 DNS 后按配置可执行 `chattr +i`；
8. 默认自动扩容 `/` 所在分区：检查/安装 `growpart`（yum/dnf: `cloud-utils-growpart`，apt: `cloud-guest-utils`），执行 `growpart <disk> <partnum>`，再按 ext/xfs 文件系统执行 `resize2fs` 或 `xfs_growfs`；
9. 执行 `bash /tmp/init.sh --update-cmdline`。

`init.sh --update-cmdline` 可能触发节点重启，SSH 断开可能是预期现象。重启恢复 SSH 后，Global 编排器会对本次 run 的目标节点执行一次性 DNS 修复：清除 `/etc/resolv.conf` 的 immutable 属性并恢复唯一 `nameserver 223.5.5.5`；不创建 systemd 持久化服务。

## 运行

从 `tools/acp-deploy-cli/` 目录执行：

```bash
python3 node-initializer/node_init.py \
  --values node-initializer/values/node-init-values.template.yaml \
  --dry-run
```

真实初始化必须显式传 `--yes`。在 skill 全流程中由 `global-orchestrator --step all --yes` 统一触发，通常不要直接运行底层命令：

```bash
python3 node-initializer/node_init.py \
  --values node-initializer/values/generated-<runId>.yaml \
  --yes \
  --state-file node-initializer/state/<runId>-state.json \
  --result-file node-initializer/state/<runId>-result.json
```

## 关键参数

| 字段 | 说明 |
|---|---|
| `agent.ip` | installer / kind Agent 机器 IP |
| `agent.packagePath` | Agent 上的 ACP 安装包路径 |
| `agent.extractDir` | 安装包解压目录 |
| `agent.initScriptRelativePath` | 解压后 `init.sh` 相对路径，通常为 `installer/res/init.sh` |
| `targets[]` | 要初始化的目标节点 |
| `init.nameserver` | 写入 `/etc/resolv.conf` 的 DNS |
| `init.lockResolvConf` | 是否执行 `chattr +i /etc/resolv.conf` |
| `init.agentRequiredCommands` | Agent / Global kind 机器在解压 installer 和同步测试镜像前必须存在的命令，默认 `wget`、`tar` 和 `skopeo` |
| `init.requiredCommands` | 目标节点初始化前必须存在的命令，默认 `iptables` 和 `tar`；可用字符串列表，或 `{command, package}` 指定命令名和包名 |
| `init.cleanupKylinRunc` | 是否在目标节点初始化前清理 Kylin 镜像预装的 `runc`，默认 `true`；先查询 RPM/DEB 包归属，未归属时按独立二进制清理；非 Kylin 节点检测后自动跳过 |
| `init.growRootPartition` | 是否自动扩容 `/` 所在分区，默认 `true`；适用于 OpenEuler 等云盘变大但根分区未自动扩容的镜像；非普通分区（如 LVM）会跳过 |
| `grub.autoFixDuplicate` | 是否自动修复重复 active `GRUB_CMDLINE_LINUX=` |

## 状态与结果

- `--state-file` 记录 `prepareAgent`（含 Agent 依赖检查和 installer 解压）和每个节点的 `installRequiredCommands`、`cleanupKylinRunc`、`copyInitScript`、`inspectGrub`、`fixGrub`、`writeResolvConf`、`growRootPartition`、`runInitScript` 状态；写入 DNS 前会清除 `/etc/resolv.conf` 的 immutable 属性。
- `--result-file` 写入机器可读 RESULT_JSON。
- `init.sh --update-cmdline` 触发重启导致 SSH 断开时，工具会记录 `rebootDisconnectTolerated` warning，不把这类预期断开误判为失败。
- `execution.continueOnError=true` 时会继续处理其他节点，并在 state 中保留失败节点和步骤。

## 单 master 注意事项

单 master Global 中，control-plane 通常也是 Agent。批量初始化时应先初始化 worker，最后初始化 Agent/master，避免 Agent 先重启导致后续节点拿不到 `init.sh`。
