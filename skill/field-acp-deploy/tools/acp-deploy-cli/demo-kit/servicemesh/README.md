# ACP 4.4 和 4.5.2 的 Service Mesh v2 演示

本版适用于新建 quick-create-democluster 单集群任务。依据 [ACP 4.4 发行说明](https://docs.alauda.io/container_platform/4.4/overview/release_notes.html)、[Mesh v2.2 安装](https://docs.alauda.io/servicemesh/2.2/installing/installing-service-mesh/install-mesh.html) 和 [Sidecar 接入示例](https://docs.alauda.io/servicemesh/2.2/installing/installing-service-mesh/application-deployment/deploying-the-bookinfo-application.html)。示例选用资源锁内的 BusyBox 构建集群内调用，无外网入口。只需客户端、两个服务版本和一个 Service。

| ACP | Multi-Network 插件 multus | servicemesh-operator2 | IstioCNI 和 Istio |
| --- | --- | --- | --- |
| 4.4.1 | v4.4.3 | stable v2.2.0-r1 | v1.30.4 |
| 4.4.2 | v4.4.11 | stable v2.2.0-r1 | v1.30.4 |
| 4.5.2 | v4.5.12 | stable v2.2.0-r1 | v1.30.4 |

## 新任务

保留 default-demo.enabled。默认 demoModules 为 [container, devops, servicemesh]，单选用 [servicemesh]。已提交的任务保留原选择。4.5.1 不启用 Mesh。

4.5.2 在 Global 验收后准备 Mesh 包，使用独立仓库。以下第 1、2 步描述 4.4 系列的预取流程。

1. downloadInstaller 期间，Core 和三个 Mesh 包并行下载。第一个 Worker 直接从内网包站下载 Mesh 包，使用 curl 返回码判断成功。
2. bootstrapPackages 与三条推送任务并发。SSH 启动一次性 TLS 接收端并传递证书指纹。Worker 经三个内网 TCP 端口并行推送到 Master。接收端按传输帧长度接收，写入 plugins/ 后回传确认。平台和 Mesh 包全部就绪后启动 setup.sh。Registry 导入由安装器控制。平台可用后由 cluster-extensions 检查目录，包缺失时用 Violet 补推。若包已就绪且 platform 目录可读取，但缺少 Mesh 或 Kiali Operator 条目，则用同版本 Violet 包注册。目录未就绪或来源、stable 版本冲突时停止，避免覆盖已有版本。
3. Global 验收后，Mesh 与容器、DevOps、日志分别启动。校验 kube-ovn 至少 v4.1.5。按官方前置要求先等 Multus 就绪，再安装 sail-operator 中的 Operator 并等待 CSV 就绪。按官方依赖顺序，在 istio-cni 使用 /etc/cni/multus/net.d，等待 IstioCNI/default Ready，再在 istio-system 安装 Istio/default，等待 Ready 和 Healthy。
4. 在共享项目 acp-demo-project 下创建独立业务命名空间 acp-mesh，使用 InPlace 策略的 istio-injection=enabled。部署 client、echo-v1、echo-v2、Service、DestinationRule 和 VirtualService。检查每个 Pod 的 istio-proxy Ready，并连续三轮验证默认请求返回 v1，带 x-demo 请求头的请求返回 v2。部署失败或回执过期时整单不通过。

## 独立运行和演示

在 tools/acp-deploy-cli 目录下执行。deploy 仅用于已通过验收的现有任务，需指定原任务号。查看 submissions/<任务号>/mesh-worker.log、mesh-acceptance.json 和 servicemesh/。包回执位于 global-orchestrator/jobs/<任务号>/servicemesh/。

```sh
python3 demo-kit/modules.py plan --modules servicemesh --version 4.4.2
python3 demo-kit/modules.py deploy --modules servicemesh --version 4.4.2 --run-id "$run" --yes
python3 demo-kit/modules.py status --modules servicemesh --version 4.4.2 --run-id "$run"
```

在对应 Global 上演示时，用以下命令查看代理、路由规则和调用结果。

```sh
kubectl -n acp-mesh get pods,virtualservice,destinationrule
kubectl -n acp-mesh exec deploy/client -c client -- wget -qO- http://echo/
kubectl -n acp-mesh exec deploy/client -c client -- wget -qO- --header 'x-demo: canary' http://echo/
```
在任务的 servicemesh 目录查看 download.*.transfer.json 和 *.wire.json。后者记录实际发送到确认的时间和字节数。两个区间的最早结束时间减最晚开始时间为重叠秒数。功能安装记录在 submissions/<任务号>/timings/mesh.*.json。

## Kiali 控制台

4.4.1 和 4.4.2 均使用 stable kiali-operator v2.27.1-r0。按[控制台安装文档](https://docs.alauda.io/servicemesh/2.2/integration/observability/kiali.html)和[指标采集文档](https://docs.alauda.io/servicemesh/2.2/integration/observability/metrics-and-mesh.html)配置。

- 4.4 系列在平台安装前，Kiali、Multus 和 Mesh Operator 三包并行下载、并行推送。Global 就绪后，Kiali Operator 与 Multus、监控准备、镜像分发同时开始。Multus 就绪后再安装 Mesh Operator。
- 与容器同选时复用平台监控。单选 Mesh 时调用平台 Prometheus 插件安装步骤，不启动容器业务应用。Istio 就绪后，灰度验收与 Kiali 部署并行。
- 控制面命名空间 istio-system 归属 cpaas-system。ServiceMonitor 采集 istiod，PodMonitor 只采集 acp-mesh 的 Envoy。登录使用平台 OIDC，监控认证由集群内 Secret 提供。
- Kiali Deployment 可用且入口返回成功或跳转后，在 mesh-acceptance.json 写入 kialiURL。登录平台后打开 /clusters/global/kiali，选择 acp-mesh。图表需要在有业务请求后等待监控采集，默认采集间隔为 60 秒。页面可访问不代表已有指标。

## 持续流量演示

client 随 Deployment 常驻，每秒约一次请求，每轮 4 次普通请求和 1 次带 x-demo: canary 的请求，分别期望返回 v1 和 v2。比例由客户端构造，路由仍按请求头匹配。日志 normal_v1=4/4 canary=v2 代表一轮成功。无需手工启动循环。

控制台和业务路由就绪后，按最近 5 分钟的 istio_requests_total 查询 client 到 echo-v1、echo-v2 的 HTTP 200 速率。等待两路均大于零，最长 7 分钟。回执中的 graphURL 直达 acp-mesh 的版本拓扑，http200RPS 记录分版本速率。页面验收时确认 client → echo → v1、v2 和 HTTP 成功率，无法登录时单独说明。暂停流量可将 acp-mesh 的 client 缩容至 0，恢复时扩至 1。
