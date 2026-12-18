# ACP 4.4.x 部署与容器演示

[Demo 模块与部署入口](field-acp-deploy/tools/acp-deploy-cli/demo-kit/README.md)

## 1.2.6 部署说明

网络或会话中断后，先用部署任务管理器的 `status --latest` 找回任务，检查任务 ID 和进程状态。进程存活时继续观察。任务失败后，先恢复网络，再按快速部署文档恢复同一个任务。不要重复申请资源。

耗时统计自动扣除有记录的任务失败到恢复间隔，以及有安装日志佐证的完成后等待时间。进程存活时发生的 VPN 超时可能仍计入耗时，单独统计时应保留网络探测记录并避免重复扣除。

4.4.x 默认 Demo 选择 Kylin V11。新机器需有 Git 和 HTTPS 网络访问、内网访问、Relay 凭据、可信账号归属和 ~/.ssh/id_rsa 密钥对。详见[新建前检查](field-acp-deploy/references/quick-start.md)。默认任务按五分钟刻度报告，失败恢复仅重跑未通过的步骤及其后续步骤。默认镜像为 `Kylin-Server_V11-x86_64`。

## 版本适配

Skill 按 ACP 版本系列维护。以 `4.4.x` 为例，`4.4.1`、`4.4.2` 和后续 `4.4` 补丁默认共用同一套部署流程和模板。系列契约统一放在 `field-acp-deploy/tools/acp-deploy-cli/series/<系列>/contract.yaml`，Demo 策略和模板与契约同目录。只有系列间的差异需要单独适配。

实际部署时填写完整版本号，按目标版本核对安装包、组件清单和摘要。`4.4.2` 是当前实测基线，也是现有 Git 分支名。快速 Demo 按完整版本选择清单和 Core 索引，缺失时停止。4.4.1 已通过离线规划。完整 Demo 实测范围见[系列流程表](field-acp-deploy/tools/acp-deploy-cli/series/README.md)。

保留本目录内两个 Skill 的相对位置。新建环境从 [Field 部署](field-acp-deploy/SKILL.md) 开始。已有平台的应用操作见 [容器演示](acp-container-demo-automation/SKILL.md)。

在本目录安装依赖并预览默认方案。预览不创建云资源。

```bash
python3 -m pip install -r field-acp-deploy/tools/acp-deploy-cli/requirements.txt -r acp-container-demo-automation/scripts/requirements.txt
cd field-acp-deploy/tools/acp-deploy-cli
python3 demo-kit/quick_demo.py plan --version 4.4.2
```

正式部署按[快速部署手册](field-acp-deploy/references/quick-start.md)执行。需要 Git、SSH、内网连通性及资源仓库读取权限。每次部署均从 GitHub 下载锁定版本的 Demo 资源。下载失败即停止。

默认五个应用通过 ACP Applications 创建。每五分钟汇总状态。交付前核对应用归属、组件、存储、指标和 Gateway 访问。旧版直接创建的工作负载不会自动迁移。

只提交经审查的源文件。运行台账、镜像缓存、凭据和现场渲染文件保留在部署机。

## 运行与恢复

Field Skill 负责云资源、平台、Operator、存储网络、调度和交付。容器 Skill 负责 Applications 的组件校验、配置差异及应用功能验收。两个目录须一起安装。默认场景的后台任务每五分钟写入 `submissions/<runId>/progress.md`。中断后沿用原任务号，先对账再恢复。
