# ACP 4.4.x 部署与演示

[部署与容器演示 Skill](skill/README.md) · [快速部署](skill/field-acp-deploy/references/quick-start.md)

部署适配按系列维护。同一系列的补丁默认共用流程和模板。当前 4.4.x 系列以 4.4.2 为实测基线，执行前请核对[适配范围与版本要求](skill/README.md#版本适配)。

公开版基于 Skill 1.2.6。4.4.2 默认使用 Kylin V11。新建前核对目标区域的镜像、授权身份和可用配额，详见[自动化覆盖范围](skill/field-acp-deploy/references/automation-coverage.md)。

## 首次使用

公开仓库可以匿名下载。离线规划和 Demo 镜像校验可在模板内执行。真实部署需使用获授权的云环境和安装包。先在 Git 仓库外创建本地配置。

```sh
umask 077
mkdir -p ~/.config/acp-demo
cp -n config.example.json ~/.config/acp-demo/site.json
```

填写本机 site.json。relay、packages、catalog、mirror 分别填写云中继、安装包、产品目录和镜像代理的主机名及可选端口，不含协议和路径。bucket 为安装包桶名。region、vpc、subnet 使用目标云环境的实际 ID。核对目标区域可用镜像目录。凭据仅通过环境或本机密钥管理工具注入，禁止放在配置中。

```sh
python3 -m venv ~/.local/share/acp-demo/venv
. ~/.local/share/acp-demo/venv/bin/activate
python3 -m pip install --prefer-binary -r skill/field-acp-deploy/tools/acp-deploy-cli/requirements.txt
python3 configure.py ~/.config/acp-demo/site.json ~/.local/share/acp-demo/4.4.2
cd ~/.local/share/acp-demo/4.4.2/skill/field-acp-deploy/tools/acp-deploy-cli
python3 demo-kit/quick_demo.py plan --version 4.4.2
```

使用生成目录中的 SKILL.md 继续部署。生成器拒绝覆盖现有安装。升级时使用新目录，在原目录续跑已有任务。运行目录可能包含平台密码、SSH 私钥副本和集群配置，请勿上传、打包或共享。配置演示使用的随机值保存在 ~/.local/state/acp-demo 下。

## 1.2.6 使用说明

用 Git 匿名读取镜像。云端操作另外需要通过组织核验的身份和个人云凭据。详见[身份与首次部署](skill/field-acp-deploy/references/ctyun-relay-credentials.md)。从空环境开始时不需要已有任务目录。

在上面生成的 CLI 目录内，用以下命令找回当前任务。查询不会创建或恢复云资源。

```sh
python3 deployment-job/deployment_job_manager.py status --latest
```

- 任务恢复优先使用原 runId。安装状态已成功时，续跑跳过节点初始化和安装提交。安装器在断网期间退出时，可用同一次安装的完整日志和实时平台检查联合验证。证据不充分时停止。
- 请求资源前核验身份、SSH 密钥、包站和现有实例。实例清单无法证明独立云盘和其他资源的剩余额度，最终配额以云端为准。
- 工作负载清单只保存脱敏副本。历史版本生成的原始文件需要单独保护。
- 适用范围为 ACP 4.4.2、Kylin V11 和默认容器 Demo。完整 DevOps 和其他系统版本不在本次实机验证范围内。

## Demo 镜像下载

[全部镜像](assets/images) · [SHA256 校验文件](SHA256SUMS) · [镜像清单](manifest.json)

每个文件都是完整的 **Linux / amd64 OCI 镜像**。无需登录 GitHub，点击文件名，再选择 **Download raw file**。默认容器 Demo 只需要前两个文件。

| 文件 | 用途 | 导入后的镜像名 |
| --- | --- | --- |
| [nginx-1.27-alpine.tar](assets/images/nginx-1.27-alpine.tar) | 前端与反向代理 | `docker.io/library/nginx:1.27-alpine` |
| [busybox-1.36.1.tar](assets/images/busybox-1.36.1.tar) | 后端、Job | `docker.io/library/busybox:1.36.1` |
| [git.tar](assets/images/git.tar) | 流水线代码拉取 | `docker.io/alpine/git:v2.47.2` |
| [python.tar](assets/images/python.tar) | 应用运行 | `docker.io/library/python:3.12-alpine` |
| [python-ci.tar](assets/images/python-ci.tar) | 测试与发布，已包含 Coverage 和 crane | `localhost/acp-demo/python-ci:3.12-coverage7.6.12` |

## 使用

使用配套 Skill 时，部署机会按需下载、校验和导入。手动下载单个文件后也可用已有的 containerd 直接导入，例如在文件所在目录执行以下命令。

```sh
ctr -n k8s.io images import --platform linux/amd64 nginx-1.27-alpine.tar
```

完整检出后可在仓库根目录执行 `sha256sum -c SHA256SUMS`。[配套工具](assets/tools) 仅用于 DevOps 扫描和发布，导入镜像无需安装。平台与数据库组件使用 ACP 官方安装包。

## 发布前检查

从干净的仓库检出工作。先运行 `python3 verify-public.py` 和 `gitleaks dir . --redact`。核对 Git 暂存区及作者邮箱，禁止加入运行目录、站点配置、凭据或原始清单。新增镜像需单独复核每层内容和分发许可，更新资源清单和锁定提交。推送后的自动检查无法撤销已公开的数据。
