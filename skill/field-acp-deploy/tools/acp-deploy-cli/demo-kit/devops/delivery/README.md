# delivery-live 端到端演示

进入 workload-1 的 acp-demo-workloads 命名空间。选择 Tekton 流水线 delivery-live。原来的 acp-demo-delivery 是基础连通性演示。

## 现场改一个版本

1. 在 GitLab 私有仓库 root/acp-demo 的默认分支编辑 release_app.py，把 VERSION 的值改为一个新版本，例如 1.2.0，提交。不要同时修改其他文件。
2. 观察 delivery-trigger 每分钟读取一次 GitLab 默认分支 HEAD，取前 16 位生成 PipelineRun 名。只处理最新提交，连续提交时可能合并为一次发布。运行中不并发发布。
3. 在 build 中依次查看 checkout、unit-tests、quality-gate、compile、nexus、harbor。测试报告交给 SonarQube，质量门禁失败会停止。编译后的 Python 字节码打成可执行 ZIP。Nexus 路径为 maven-releases/io/alauda/release/版本-短提交号/。流水线重新下载制品，校验 SHA-256 后用它构建 OCI 层，推送至 Harbor 的 acp-demo/release。
4. rollout 按 Harbor 返回的镜像摘要更新 delivery-live。等待新副本可用，verify 分别请求集群 Service 和 32101 端口，核对页面、健康检查、版本号和完整提交号。刷新工作节点 A 的 32101 端口页面，对照 GitLab 的短提交号。/version 返回完整提交号。
5. 新提交未通过质量门禁时，页面保持上一成功版本。发布超时会尝试恢复前一镜像。最终 HTTP 验证失败会标记流水线失败，需检查日志，不会自动恢复。

## 下次部署和留证

在仓库根目录使用以下命令。run 取本次 quick-create-acp 任务 ID。新环境的 all 已包含 delivery 步骤。已有基础应用和示例仓库的 4.4.2 环境可直接运行 delivery。已有运行环境演示新版本直接在 GitLab 提交，无须重新执行部署。

```bash
kit=skill/field-acp-deploy/tools/acp-deploy-cli/demo-kit/devops
"$kit/run.sh" delivery "$run"
"$kit/run.sh" access "$run"
python3 "$kit/delivery/evidence.py" "$run" "$pipelineRun"
```

access 会生成仅本机账户可读的登录信息文件。证据和渲染 YAML 放在 work/replay-运行ID。evidence 需在下一次发布前执行，它会对比正在运行的镜像和 HTTP 响应。需要对同一提交重试时运行 `python3 "$kit/delivery/retry.py" "$run" "$fullCommit"`。retry 不改变已有记录。初次部署使用预置样例，commit.py 仅用于初始化或重置已知示例，不要用它覆盖客户代码。

## 范围

- Python 3.12、Git、crane、coverage 和 SonarScanner 均固定摘要。部署机通过 SSH 直接向节点导入已含 Coverage 和 crane 的 CI 镜像，NFS 只提供构建用 Python 基础包和扫描器，运行时为本次 Harbor 地址增加单独的 HTTP 注册表配置。无需 Docker 守护进程或特权构建容器。
- GitLab 仓库读取、SonarQube 项目分析、Nexus 制品发布、Harbor 项目推送与拉取使用独立凭据。部署身份只允许读取和修改 delivery-live Deployment。测试身份不挂载集群令牌。触发器可在此演示命名空间创建 PipelineRun。
- 仅适用于受信的临时内网和受控演示仓库。各服务使用 HTTP，非生产配置。仓库和 Harbor 的临时身份有效期约两天，超过这段时间要更新身份。机器本身预计约 8 小时回收。
- 正常发布会保留历史 PipelineRun、镜像及制品。每个提交都能追溯。初次调试记录包含旧提交缺少应用文件、测试覆盖不足和临时目录待审查等失败案例。
