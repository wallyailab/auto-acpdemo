# 本地 ACP Deployment Job Manager

支持 Global values 与场景 spec 两种输入。场景使用 `start --workflow-kind scenario-workflow --spec <CLI 内的临时 spec 路径> --run-id <runId> --yes`。提交前按[系列契约](../series/README.md)验证完整补丁和清单。任务目录保留 spec.yaml 副本。场景定义目录只存内置模板。

## 命令

从 `tools/acp-deploy-cli/` 执行：

```bash
python3 deployment-job/deployment_job_manager.py start \
  --values global-orchestrator/values/values-<runId>.yaml \
  --run-id <runId> \
  --yes
```

`start` 会复制一份 values 到任务目录，创建 run/cluster 两类锁，然后立即启动脱离当前 CLI 生命周期的独立 Worker。Worker 支持有限的、可审计的自动恢复：对于当前 values 声明的节点发生 SSH `known_hosts` 指纹冲突时，只清理本次任务节点的旧记录并最多重试一次；对于下载/初始化前置阶段的临时 SSH 连接错误最多退避重试两次。不会自动关闭全局主机密钥校验，也不会对 `installGlobal` 状态未知的任务自动重试。Worker 最终仍调用：

```text
global_orchestrator.py --values <job-values> --step all --yes
```

企业微信用户不需要看到内部脚本命令，机器人提供以下自然语言查询入口：

```text
部署状态 <runId>
部署日志 <runId>
```

运维人员在机器上仍可使用 Job Manager 的 `status`/`logs` 子命令进行排障。

`status` 只返回紧凑状态摘要，不读取或输出完整 Worker 日志和完整 verify 检查树，因此即使部署仍在后台等待也会立即返回。摘要包括当前阶段、Worker 存活状态、各编排阶段状态、最后错误和通知发送结果。

完成后可执行只读验证：

```bash
python3 deployment-job/deployment_job_manager.py verify --run-id <runId>
```

Worker 丢失或任务中断时，使用：

```bash
python3 deployment-job/deployment_job_manager.py resume --run-id <runId>
```

恢复会校验 values hash 和 Global 身份，然后启动一次 `global_orchestrator.py --step all --yes --resume`。编排器读取已有 orchestrator state，跳过已成功/已跳过阶段，从第一个未完成阶段连续执行后续阶段；因此一次 `resume` 不会在每个阶段完成后正常退出。

场景 workflow 使用独立的人工阶段重试入口，不复用 Global-only 的 values resume：

```bash
python3 deployment-job/deployment_job_manager.py retry \\
  --run-id <runId> \\
  --stage create-global-havip \\
  --yes \\
  --reason "已人工确认上次 HAVIP 未创建，可重新提交"
```

`retry` 仅接受 `workflowKind: scenario-workflow`，必须指定冻结 `phaseOrder` 中的阶段、`--yes` 和非空 `--reason`。它会回写 `job-state.json`、追加 `events.jsonl`，并从指定阶段继续后续阶段；已成功的前置阶段不会隐式重跑。`unknown`、运行中的阶段、依赖未成功、Worker 仍存活或资源归属无法确认时仍 fail closed；`--force-retry` 只用于显式重跑已成功阶段，不能绕过远端状态和身份校验。普通 `resume` 不会隐式重复提交未知的 ECS/HAVIP mutation。

恢复到 `installGlobal` 时，若 `platform-install-state.json` 没有 `postConfig.status=success`，Job Manager 只读检查 installer `/health`，HTTP 200 即允许提交新的 `/api/config`；不要求用户额外传重试参数。若已有 `postConfig.status=success`，则必须显式使用受控恢复，并要求 `/api/progress` 明确为 `Failed`，避免重复提交。

如果已有提交记录、installer `/api/progress` 明确为 `Failed`，且失败由 values 配置错误导致，必须提供修复后的总 values 执行受控恢复：

```bash
python3 deployment-job/deployment_job_manager.py resume \\
  --run-id <runId> \\
  --retry-install-global \\
  --repair-values global-orchestrator/values/values-<runId>.yaml
```

Job Manager 会先校验 Global 身份未变化、确认修复后 hash 不同并执行 `plan-only`；通过后才更新任务 values 快照、只读确认 installer 状态，并把 `--retry-install-global` 传给编排器。`Unknown`、网络探测失败、仍在安装、已成功、未提供修复 values 或修复 values 未通过 `plan-only` 时均 fail closed。该选项是有意的变更操作，不能由普通状态查询隐式触发；禁止直接修改 generated values 后重提。

## 任务文件

任务运行目录位于 `global-orchestrator/jobs/<runId>/`，包含：

- `request.json`：请求元数据和原始 values 路径；
- `values.yaml`：任务使用的 values 快照；
- `job-state.json`：状态、Worker PID/PGID、阶段和错误摘要；
- `worker.log`：经 `redact_text()` 处理的 Worker 日志；
- `events.jsonl`：任务事件；
- `lock` 信息由 `global-orchestrator/locks/` 管理。

这些路径是运行产物，不应提交到 Git。Worker 日志不包含 token、密码、registry secret、kubeconfig 或私钥内容；原始 values 仍遵循现有运行产物和凭据管理规则。

## 当前边界

- 只支持本地 Job Manager，不实现企业微信智能机器人入站回调；未来 Claude CLI 或企业微信智能机器人均应调用相同 CLI/受控本地接口。
- 通知机器人继续使用 `notifier/notify.py`，不与智能机器人入口混用。
- 不提供资源释放、取消、任意命令执行或任意路径读取能力。
- 当前 `resume` 对 Global 安装阶段 fail closed；后续应增加基于 installer `/api/progress` 的 reconcile，再允许安全续接。
