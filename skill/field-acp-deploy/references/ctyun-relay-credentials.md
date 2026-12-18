# 云端身份与凭据

真实部署前先按仓库 README 在仓库外生成配置副本。通过运行环境提供个人 CTYUN_RELAY_AK 和 CTYUN_RELAY_SK。禁止将密钥写入仓库、聊天、命令行或日志。通过可信的 ANTHROPIC_AUTH_TOKEN 身份或 CTYUN_OWNER_LEDGER 指向的同账号历史台账核实归属。缺少归属证据时停止。确认 SSH 密钥、网络、资源配额和系统镜像。公开 Demo 镜像无需 GitHub 账号。云平台、安装包访问和应用凭据均由部署方独立提供。


## 首次使用

1. 在可信运行环境注入个人 Relay AK/SK。新用户使用组织提供、已包含账号归属的 ANTHROPIC_AUTH_TOKEN，不依赖旧台账。普通 API 密钥不一定包含该标识，禁止手工拼接。
2. 已经部署过的用户也可设置 CTYUN_OWNER_LEDGER，指向自己的实例台账。程序核对个人凭据指纹和唯一归属。旧台账缺失身份字段时，请向管理员获取可信身份。
3. 执行 `python3 instance-manager/ctyun_instance_manager.py list --page-size 50`，确认实例及配额。出现归属错误时停止，不把空结果当作授权。
4. 首次下单前核对站点、SSH 密钥对、依赖和目标系统。不要运行其他用户生成的私有配置副本。
