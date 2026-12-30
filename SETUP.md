# 首次安装与本机配置

下载 [4.5.2 分支](https://github.com/wallyailab/auto-acpdemo/tree/4.5.2) 并解压，在含 configure.py 的仓库根目录操作。使用支持 Bash、SSH 和 Python 3.9 或更高版本的电脑。离线规划和 Demo 镜像校验可在模板内执行。真实部署需使用获授权的云环境和安装包。先在 Git 仓库外创建本地配置。

```sh
umask 077
mkdir -p ~/.config/acp-demo
cp -n config.example.json ~/.config/acp-demo/site.json
```

如果已有旧版配置，请对照 config.example.json 补充 objectInternal 和 objectPublic。两者分别是内网包站允许跳转的 HTTP 内部地址和 HTTPS 对象存储主机名，不含协议和路径。IPv6 地址加方括号。请向站点管理员确认，未配置时拒绝对应的重定向。

填写本机 site.json。relay、packages、catalog、mirror 分别填写云中继、安装包、产品目录和镜像代理的主机名及可选端口，不含协议和路径。bucket 为安装包桶名。region、vpc、subnet 使用目标云环境的实际 ID。核对目标区域可用镜像目录。凭据仅通过环境或本机密钥管理工具注入，禁止放在配置中。

```sh
python3 -m venv ~/.local/share/acp-demo/venv
. ~/.local/share/acp-demo/venv/bin/activate
python3 -m pip install --prefer-binary -r skill/field-acp-deploy/tools/acp-deploy-cli/requirements.txt
python3 configure.py ~/.config/acp-demo/site.json ~/.local/share/acp-demo/4.5.2
cd ~/.local/share/acp-demo/4.5.2/skill/field-acp-deploy/tools/acp-deploy-cli
python3 demo-kit/modules.py plan --version 4.5.2
```

使用生成目录中的 SKILL.md 继续部署。生成器拒绝覆盖现有安装。升级时使用新目录，在原目录续跑已有任务。运行目录可能包含平台密码、SSH 私钥副本和集群配置，请勿上传、打包或共享。配置演示使用的随机值保存在 ~/.local/state/acp-demo 下。


将生成目录下的两个 Skill 一起加载到 AI 工具。部署、恢复和回收请使用同一份本机配置。

实际申请资源前，由本机凭据管理工具向部署进程提供 CTYUN_RELAY_AK、CTYUN_RELAY_SK。还需核验[账号归属](skill/field-acp-deploy/references/ctyun-relay-credentials.md)并准备可用的 SSH 密钥对。site.json 只填写网络与服务地址，不放个人密钥。


## 日志扩展

发布目录不包含安装包或部署缓存。4.5.2 默认仅部署容器、DevOps 和 ServiceMesh。如需在 4.4.1、4.4.2 或 4.5.1 的私有环境启用日志，先将官方 `alauda-log-quickstart-v4.4.0.tgz` 放入生成目录的 `skill/field-acp-deploy/tools/acp-deploy-cli/demo-kit/logging/`，脚本将校验 SHA-256。不要将私有运行目录提交到仓库。
