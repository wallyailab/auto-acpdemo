# instance-manager

`instance-manager` 是一个基于 `ctyun-relay` 中继版 API 的天翼云 ECS 实例管理工具，当前支持：

- 创建单组同规格云主机；
- 快捷创建 ACP 测试/部署常用机器组：1 台 4C8G + 2 台 8C16G，并把 8C16G 数据盘挂载到 `/cpaas`；
- 按精确 `instanceID` 主动释放云主机。

脚本位置：

```text
acp-deploy-cli/instance-manager/ctyun_instance_manager.py
```

## 运行前准备

必须先在当前 shell 环境中导入 relay AK/SK：

```bash
export CTYUN_RELAY_AK='你的 relay AK'
export CTYUN_RELAY_SK='你的 relay SK'
```

脚本也兼容以下环境变量名，但推荐使用 `CTYUN_RELAY_AK/CTYUN_RELAY_SK`：

```text
CTYUN_AK / CTYUN_SK
AK / SK
ak / sk
```

SSH 公钥默认按顺序读取：

```text
~/.ssh/id_rsa.pub
~/.ssh/id_ed25519.pub
~/.ssh/id_ecdsa.pub
```

也可以用 `--ssh-public-key` 指定。skill 全流程里建议显式传 `ssh.publicKeyFile`，默认是 `~/.ssh/id_rsa.pub`。

## 默认 relay 参数

以下为模板示例，部署时使用目标环境配置。

| 参数 | 默认值 |
|---|---|
| endpoint | `https://relay.invalid` |
| regionID | `00000000000000000000000000000000` |
| VPC | `00000000-0000-0000-0000-000000000001` |
| 子网 | `00000000-0000-0000-0000-000000000002` |
| Ubuntu 22.04 imageID | `b3dec590-a0a8-46e0-975f-b97e9503f69d` (当前 relay 实测可用；目录漂移时仍需创建前校验) |
| imageType | `1`（公共镜像）；私有镜像使用 `0` |
| bootDiskType | `SSD` |
| extIP | `0`（不申请公网 IP） |
| onDemand | `true` |

注意：不要手动传 `owner/team/created-by` 标签；这些是 relay 保留标签，由 relay 自动注入。

## 查看帮助

```bash
python3 acp-deploy-cli/instance-manager/ctyun_instance_manager.py --help
python3 acp-deploy-cli/instance-manager/ctyun_instance_manager.py create --help
python3 acp-deploy-cli/instance-manager/ctyun_instance_manager.py create-acp-set --help
python3 acp-deploy-cli/instance-manager/ctyun_instance_manager.py release --help
python3 acp-deploy-cli/instance-manager/ctyun_instance_manager.py list --help
```

## 批量查询已开通机器

`list` 使用 relay 的 `POST /v4/ecs/list-instances` 接口查询当前账号可见资源，并在本地按远端 `description` 的 `owner=<owner>;team=<team>;by=ctyun-relay` 归属描述过滤。当前账号身份从 `ANTHROPIC_AUTH_TOKEN` 的 `team_owner` 标识读取，例如 `exampleteam_sampleuser` 匹配 `owner=sampleuser;team=exampleteam;by=ctyun-relay`。本地 `instances-state.json`（可选缓存） 仅作为可选缓存，不再是查询前置条件。它是只读操作，不需要 `--yes`。用户传入的 `--page-size` 最大支持 50，工具会按 relay 实际单次最大 50 条查询。

```bash
python3 acp-deploy-cli/instance-manager/ctyun_instance_manager.py list \\
  --region-id <regionID> \\
  --page-size 50
```

可选地使用 `--page-no`、`--state active`、`--keyword <名称/IP/ID>`、`--instance-name <实例名>` 或重复传入 `--instance-id <instanceID>` 过滤。显式 `--instance-id` 会通过远端详情再次校验 `owner/team/by` 归属描述；本地台账缺失不会阻断查询。查询结果会输出 `RESULT_JSON` 风格的结构，并可用 `--result-file` 保存查询快照；AK/SK 只从环境变量读取，不写入结果。

历史台账中的 `creatorCredentialFingerprint` 仅用于缓存审计，不作为查询或释放的强制条件；远端 `description` 的 `owner/team/by` 匹配才是当前账号归属校验。仍需精确传入 instanceID，不支持按 owner 全量释放。

## 创建单组同规格机器

真实创建云主机必须显式传入 `--yes`；不加 `--yes` 时只预览创建请求，不调用创建 API。

创建 1 台 2C4G、Ubuntu 22.04、100G 系统盘机器（当前优先使用有资源的 s2 系列）：

```bash
python3 acp-deploy-cli/instance-manager/ctyun_instance_manager.py create \
  --name-prefix acp-ai-2c4g \
  --flavor-name s2.large.2 \
  --count 1 \
  --boot-disk-size 100 \
  --yes
```

创建 1 台 4C8G、100G 系统盘机器：

```bash
python3 acp-deploy-cli/instance-manager/ctyun_instance_manager.py create \
  --name-prefix acp-ai-4c8g \
  --flavor-name s2.xlarge.2 \
  --count 1 \
  --boot-disk-size 100 \
  --yes
```

创建 2 台 8C16G、100G 系统盘 + 100G 数据盘，并挂载到 `/cpaas`：

```bash
python3 acp-deploy-cli/instance-manager/ctyun_instance_manager.py create \
  --name-prefix acp-ai-8c16g \
  --flavor-name s2.2xlarge.2 \
  --count 2 \
  --boot-disk-size 100 \
  --data-disk-size 100 \
  --mount-data-disk /cpaas \
  --per-instance \
  --yes
```

说明：带数据盘且带 `cloud-init` 脚本时，推荐使用 `--per-instance` 逐台创建。脚本内部会把挂载脚本写成 `write_files.encoding: gz+b64`，避免天翼云侧 WAF 拦截明文多行 shell。

## 私有镜像

公共镜像默认使用 `--image-type 1`。用户传 `--image-name` 时，工具会先查 `image-catalog.json` 的 `imageName` / `aliases`；命中则使用 catalog 中的 imageID/imageType；未命中且未指定私有镜像时按公共镜像处理（`imageID=imageName`，公共镜像 name 与 ID 一致）。私有镜像底层创建 API 仍必须使用 imageID；如果明确传 `--private-image` 但 catalog 未命中，工具会要求改用 `--image-id <private-image-id>` 或先维护 catalog。厂商公开的默认登录密码可以维护在 catalog 的 `defaultPassword` 字段；非公开密码使用 `defaultPasswordEnv`。

```bash
python3 acp-deploy-cli/instance-manager/ctyun_instance_manager.py create \
  --name-prefix oe2403-private \
  --flavor-name s2.large.2 \
  --boot-disk-size 50 \
  --image-name openEuler-24.03-SP1 \
  --private-image \
  --yes
```

如果 catalog 中同名镜像不唯一，工具会提示候选 imageID，此时改用 `--image-id <id> --image-type 0`。

OpenEuler 私有镜像已验证 SSH key 注入不生效，但默认 root 密码可登录。对于 `image-catalog.json` 中配置了 `defaultPassword` 或 `defaultPasswordEnv`，且 `postCreateInjectSshKey=true` 的镜像，工具会在创建完成并拿到私网 IP 后自动执行 `ssh-copy-id`，把 `--ssh-public-key` 指定的 key 注入到主机。state/result 只记录 `passwordSource`，不会记录密码明文。

## 快捷创建 ACP 常用三台机器

等价于创建：

- 1 台 `s2.xlarge.2`：4C8G，100G 系统盘；
- 2 台 `s2.2xlarge.2`：8C16G，100G 系统盘 + 100G 数据盘挂载 `/cpaas`。

```bash
python3 acp-deploy-cli/instance-manager/ctyun_instance_manager.py create-acp-set \
  --batch acp-ai-$(date +%m%d%H%M) \
  --yes
```

创建完成后，脚本会输出 `RESULT_JSON`，其中包含：

- `masterOrderID`
- `masterOrderNO`
- `instanceID`
- `instanceName`
- `privateIP`
- `flavor`
- `image`
- `attachedVolume`

也可以保存本次执行结果快照：

```bash
python3 acp-deploy-cli/instance-manager/ctyun_instance_manager.py create-acp-set \
  --batch acp-ai-$(date +%m%d%H%M) \
  --result-file ./ctyun-result.json \
  --yes
```

## 状态台账文件

脚本默认会维护一个 JSON 状态台账：

```text
acp-deploy-cli/instance-manager/instances-state.json
```

创建成功后会自动 upsert：

- `orders[]`：订单记录，包含 `masterOrderID`、`masterOrderNO`、实例 ID 列表；
- `instances[]`：实例记录，包含 `instanceID`、实例名、内网 IP、规格、镜像、磁盘、生命周期状态，以及可选的创建时 relay AK `creatorCredentialFingerprint` 缓存。该指纹不包含 AK/SK 明文，用于审计和结果记录，不作为后续查询或释放的强制条件。

释放成功或释放请求下发后也会自动更新同一个台账：

- `lifecycle=running`：当前记录为运行中；
- `lifecycle=release_requested`：已下发释放，但未等待到最终删除；
- `lifecycle=released`：已确认释放完成；
- `releasedAt`：释放确认时间。

可以通过 `--state-file` 指定其他台账路径：

```bash
python3 acp-deploy-cli/instance-manager/ctyun_instance_manager.py create \
  --name-prefix test-2c4g \
  --flavor-name s2.large.2 \
  --state-file ./my-instances.json \
  --yes
```

`--result-file` 是单次执行结果快照；`--state-file` 是持续维护的机器台账。后续 AI 应优先读取 `instances-state.json`（可选缓存） 来判断已有机器和释放状态。state/result 写入前会创建父目录，并尽量设置为 `0600`。

创建过程中每个订单成功后会尽早更新台账；如果后续查询实例详情失败，台账至少会保留 `masterOrderID`、`masterOrderNO` 和 `instanceIDList`，对应实例会标记为 `lifecycle=partial`。顶层异常会写入 `lastError` 和 `events[]`。

## dry-run

只打印将要提交的请求体，不调用创建 API：

```bash
python3 acp-deploy-cli/instance-manager/ctyun_instance_manager.py create \
  --name-prefix test-2c4g \
  --flavor-name s2.large.2 \
  --count 1 \
  --dry-run
```

`dry-run` 输出中会隐藏 `userData` 明文，只显示 base64 长度。

## 主动释放机器

释放是不可逆操作。脚本要求精确传入 `instanceID`，不支持“释放所有机器”或按标签全量释放。每个目标必须通过远端详情中的 `owner/team/by` 归属校验，并保持 `--yes` 确认；本地创建台账仅作为可选缓存和释放结果记录，不再是前置条件。

默认只预览释放计划，不会关机或删除：

```bash
python3 acp-deploy-cli/instance-manager/ctyun_instance_manager.py release \
  00000000-0000-0000-0000-000000000003
```

真正执行释放必须加 `--yes`：

```bash
python3 acp-deploy-cli/instance-manager/ctyun_instance_manager.py release \
  00000000-0000-0000-0000-000000000003 \
  00000000-0000-0000-0000-000000000004 \
  00000000-0000-0000-0000-000000000005 \
  --yes
```

执行释放后会自动更新 `instances-state.json`（可选缓存）。如果释放时使用了自定义台账路径，释放时也要传同一个 `--state-file`。

释放流程：

1. 逐个查询 `instance-details`，并校验远端 `owner/team/by` 与当前账号的 `team_owner` 一致；
2. 如果本地缓存存在，则额外校验实例名称、内网 IP、VPC 和 region 一致；
3. 打印已通过身份校验的释放计划；
4. 对 `running` 状态机器调用 `POST /v4/ecs/batch-stop-instances`；
5. 轮询 `POST /v4/ecs/instance-status-list`，等待机器到 `stopped`；
6. 调用 `POST /v4/ecs/batch-delete-instances`；
7. 继续轮询 `instance-status-list`，直到实例从状态列表消失或进入终态。

目标区域 注意事项：

- 释放前必须先关机到 `stopped`；
- `batch-delete-instances` 不要带 `deleteVolume/deleteEip`；随主机创建的系统盘和数据盘会随主机释放；
- 不要对同一台机器并发/重复下发释放订单。

强制关机释放：

```bash
python3 acp-deploy-cli/instance-manager/ctyun_instance_manager.py release \
  <instance-id> \
  --force-stop \
  --yes
```

不等待释放完成：

```bash
python3 acp-deploy-cli/instance-manager/ctyun_instance_manager.py release \
  <instance-id> \
  --yes \
  --no-wait
```

## 常用规格

| 规格 | 优先 flavorName | 备用 flavorName |
|---|---|---|
| 2C4G | `s2.large.2` | `s3.large.2` / `s6.large.2` |
| 4C8G | `s2.xlarge.2` | `s3.xlarge.2` / `s6.xlarge.2` |
| 8C16G | `s2.2xlarge.2` | `s3.2xlarge.2` |
| 16C32G | `s2.4xlarge.2` | - |

当前目标区域环境优先尝试 `s2` 系列；`s3` / `s6` 可能返回 `available=false`。

脚本默认会调用 `/v4/ecs/flavor/list` 校验规格是否存在且 `available=true`。如确实需要跳过，可加：

```bash
--skip-flavor-check
```

## TTL

不传 `--ttl-hours` 时使用 relay 默认 TTL，文档当前为最大 8 小时。

如需显式指定较短 TTL：

```bash
--ttl-hours 4
```

`--ttl-hours` 会生成 `expire-date` 标签。不要自己传 `owner/team/created-by`。

## 给后续 AI 的使用建议

1. 创建前先读本 README，再根据需求选择 `create` 或 `create-acp-set`。
2. 如果要创建多台带数据盘并挂载路径，优先加 `--per-instance`。
3. 创建成功后保存 `RESULT_JSON`，后续释放必须用其中的 `instanceID` 精确释放。
4. 释放前先不加 `--yes` 预览一次，确认实例名/IP 无误后再加 `--yes`。
5. 不要实现“释放全部”“按 owner 全量释放”这类高风险操作。
