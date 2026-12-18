# acp-verify

ACP 部署通用只读检查工具，用来替代临时生成的 Python / shell 检查脚本。

## Global 完整检查

```bash
python3 acp-verify/acp_verify.py global \
  --ssh-host <global-ip> \
  --installer-endpoint http://<global-ip>:8080 \
  --console-url https://<global-ip> \
  --state-file acp-verify/state/global-verify-state.json \
  --result-file acp-verify/state/global-verify-result.json
```

默认检查项：

- installer `/api/progress` 顶层 `status == Success`

Global 默认同时校验 installer、节点、ClusterModule、AppRelease、系统 Pod、Console 和版本对应的 Required Aligned Modules。原始机器 JSON 在内部解析后再对输出脱敏，不能因日志脱敏破坏 JSON 而移除验收门禁。

```bash
python3 acp-verify/acp_verify.py global \
  --ssh-host <global-ip> \
  --installer-endpoint http://<global-ip>:8080 \
  --include-kubernetes-checks
```

附加检查包括 Kubernetes nodes Ready、无非 Running/Succeeded 的异常 Pod、`clustermodule/global` Completed/Healthy 和 Console HTTPS/HTTP 可达；它们的失败只反映诊断结果，不改变默认 Global 完成门槛。

## 单项检查

```bash
python3 acp-verify/acp_verify.py installer-progress --installer-endpoint http://<ip>:8080
python3 acp-verify/acp_verify.py nodes --ssh-host <global-ip>
python3 acp-verify/acp_verify.py pods --ssh-host <global-ip>
python3 acp-verify/acp_verify.py clustermodule --ssh-host <global-ip> --name global
python3 acp-verify/acp_verify.py console --console-url https://<global-ip>
```

## 输出

- stdout 固定输出 `VERIFY_RESULT:` 和 `RESULT_JSON:`。
- `--state-file` 会写入阶段状态和错误信息。
- `--result-file` 会写入机器可读结果。
- state/result 会自动脱敏，并尽量设置为 `0600`。

不要把 kubeconfig 内容、私钥内容、密码或 registry secret 写入参数、state 或 result；只传路径或环境变量名。
