# 单 HAProxy 配置

该目录为天翼云 ctyun-relay 的 ACP 验证环境提供 HAProxy TCP 代理模板。`global-ha-haproxy` 为 Global 和 Workload 各创建一台 HAProxy，替代自建 VIP/HAVIP；不提供 HAProxy 自身高可用，任一 HAProxy 故障只影响对应集群入口。

## 固定规格

由 `scenarios/global-ha-haproxy.yaml` 创建两台 Ubuntu 云主机，Global 与 Workload 各一台：

- 规格：2C4G，`s2.large.2`
- 系统盘：40G
- 安装：`apt-get update && apt-get install -y haproxy`

Global control-plane 为 3 台、Global worker 为 2 台；Workload control-plane 和 Workload worker 各 3 台。ACP 节点均为 8C16G、50G 系统盘加 50G SATA 数据盘。资源总量为 92C/184GiB/1180GiB。HAProxy 与 ACP 节点使用相同的 SSH key 规则；不要在模板、values 或日志中写入密码、token、私钥或真实历史 IP。

## 端口映射

| 入口 | 后端端口 | 后端节点来源 |
|---|---:|---|
| Global listener `443` | 443 | 3 个 Global control-plane |
| Global listener `6443` | 6443 | 3 个 Global control-plane |
| Global listener `11443` | 11443 | 3 个 Global control-plane |
| Workload listener `6443` | 6443 | 3 个 Workload control-plane |
| Workload listener `11780` | 11780 | 3 个 Workload control-plane |
| Workload listener `11781` | 11781 | 3 个 Workload control-plane |

Global 与 Workload 使用不同 HAProxy 实例和不同模板：`haproxy.cfg.template` 只渲染 Global，`haproxy-workload.cfg.template` 只渲染 Workload。两个 `6443` 因此绑定不同地址；11780/11781 后端使用本次创建的三台 Workload control-plane，不得猜测。

## 使用

1. 复制 `values/haproxy-values.template.yaml` 为带唯一 runId 的运行文件，例如 `values/values-<runId>.yaml`。
2. 替换 Global 监听地址和三个 Global control-plane 后端 IP。
3. 渲染并校验：

```bash
python3 haproxy/render_haproxy_config.py render \
  --values haproxy/values/values-<runId>.yaml \
  --output haproxy/output/<runId>/haproxy.cfg \
  --check
```

`--check` 在本机存在 `haproxy` 时执行 `haproxy -c -f`；否则至少执行结构化检查。渲染器会拒绝未替换占位符、无效 IP、两个相同的 6443 监听地址、已释放验证环境地址和疑似敏感内容。

## 远端安装与切换

在 HAProxy 节点执行：

```bash
apt-get update
apt-get install -y haproxy
cp /etc/haproxy/haproxy.cfg /etc/haproxy/haproxy.cfg.bak.<runId>
haproxy -c -f /tmp/haproxy.cfg.<runId>
cp /tmp/haproxy.cfg.<runId> /etc/haproxy/haproxy.cfg
systemctl reload haproxy
systemctl status haproxy --no-pager
```

先校验临时配置，校验失败时不得覆盖旧配置。Global values 中的 Console/API/registry 外部入口使用 Global listener 地址。installer API 仍然是 `http://<installerHost.ip>:8080`，不要把 HAProxy 的 `443` 或 `11443` 当作 installer API。

## 回滚

```bash
cp /etc/haproxy/haproxy.cfg.bak.<runId> /etc/haproxy/haproxy.cfg
haproxy -c -f /etc/haproxy/haproxy.cfg
systemctl reload haproxy
```

切换 ACP endpoint 前，从可访问网络检查 Global 的 `443/6443/11443`。任一后端地址或端口未确认时，保留旧配置，不切换 ACP endpoint。
