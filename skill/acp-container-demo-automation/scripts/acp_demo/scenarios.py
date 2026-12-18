"""Behavior checks against live ACP APIs. Transient exercises are opt-in."""
from __future__ import annotations

import copy
import json
import time
import uuid
from typing import Any, Dict, List

from .catalog import DEMO_CATALOG, LABEL_DEMO, LABEL_MANAGER, LABEL_VALUE, _labels
from .client import ApiError


def service_text(client, env, service, path):
    base = f'{client.prefix}/{env.cluster}/api/v1/namespaces/{env.namespace}'
    return client.request_text(f'{base}/services/http:{service}:80/proxy/{path.lstrip("/")}')


def pods(client, env, demo):
    return [p for p in client.list_resources('v1', 'Pod', env.namespace) if p['metadata'].get('labels',{}).get(LABEL_DEMO)==demo]


def ready_pods(client, env, demo):
    return [p for p in pods(client, env, demo) if not p['metadata'].get('deletionTimestamp') and any(x.get('type')=='Ready' and x.get('status')=='True' for x in p.get('status',{}).get('conditions',[]))]


def wait_until(client, env, predicate):
    deadline = time.monotonic()+float(env.defaults.get('timeout_seconds',180))
    while True:
        if predicate():
            return
        if time.monotonic() >= deadline:
            raise ApiError('功能验收等待超时')
        client.wait(2)


def check(result, name, action):
    try:
        detail=action()
        result.append({'name': name, 'status':'PASS', 'detail': detail or '实际行为验证通过'})
    except ApiError as exc:
        result.append({'name':name,'status':'BLOCKED' if exc.status_code==404 else 'FAIL','detail':str(exc)})
    except (AssertionError, ValueError) as exc:
        result.append({'name':name,'status':'FAIL','detail':str(exc) or '实际行为不符合预期'})


def require(value, message):
    if not value:
        raise AssertionError(message)


def network_probe(client, env, name, allowed, ip):
    label=_labels('network-probe')
    if allowed:
        label['acp.autodemo/access']='allowed'
    url=f'http://{ip}/healthz'
    command=f'wget -q -T 3 -O /tmp/body {url}; test "$(cat /tmp/body)" = ok' if allowed else f'if wget -q -T 3 -O /tmp/body {url}; then echo unexpected-connection; exit 1; else echo blocked-as-expected; fi'
    resource={'apiVersion':'batch/v1','kind':'Job','metadata':{'name':name,'namespace':env.namespace,'labels':label},'spec':{'backoffLimit':0,'activeDeadlineSeconds':30,'ttlSecondsAfterFinished':120,'template':{'metadata':{'labels':label},'spec':{'restartPolicy':'Never','containers':[{'name':'probe','image':env.image('worker',''),'imagePullPolicy':'Never' if env.registry.get('preloaded') else 'IfNotPresent','command':['sh','-c',command],'resources':{'requests':{'cpu':'10m','memory':'16Mi'},'limits':{'cpu':'100m','memory':'32Mi'}}}]}}}}
    if env.registry.get('image_pull_secret'):
        resource['spec']['template']['spec']['imagePullSecrets']=[{'name':env.registry['image_pull_secret']}]
    if env.defaults.get('tolerations'):
        resource['spec']['template']['spec']['tolerations']=env.defaults['tolerations']
    client.apply_resource(resource)
    def finished():
        actual=client.get_resource(resource)
        status=actual.get('status',{})
        if status.get('failed'):
            raise AssertionError('网络探测失败，预期'+('允许连接' if allowed else '阻断连接'))
        return status.get('succeeded',0)>0
    wait_until(client,env,finished)
    return '独立 Pod 对已就绪服务执行实际 HTTP 探测，'+('连接成功' if allowed else '连接被阻断')


def run_checks(client, env, selection: List[str], exercise=False) -> List[Dict[str,Any]]:
    result=[]
    if not hasattr(client,'request_text'):
        return [{'name':demo+'/behavior-checks','status':'BLOCKED','detail':'内存客户端仅验证模拟资源结构，未执行集群功能验收'} for demo in selection]
    for demo,service in [('web-basic','acp-demo-web'),('config-secret','acp-demo-config'),('release-rollback','acp-demo-release'),('observability','acp-demo-observe')]:
        if demo in selection:
            check(result, demo+'/service-http', lambda service=service: require(service_text(client,env,service,'healthz').strip()=='ok','健康接口不符合预期'))
    if 'config-secret' in selection:
        def configuration():
            data=json.loads(service_text(client,env,'acp-demo-config','cgi-bin/config'))
            require(all(data.get(k) is True for k in ['config_matches','secret_env_matches','secret_file_matches']),'配置或 Secret 注入验证失败')
            return 'ConfigMap 环境变量及文件、Secret 环境变量及文件均匹配，报告不包含 Secret 值'
        check(result,'config-secret/injection',configuration)
    if 'rbac' in selection:
        for verb,expected in [('list',True),('delete',False)]:
            def permission(verb=verb,expected=expected):
                body={'apiVersion':'authorization.k8s.io/v1','kind':'SubjectAccessReview','spec':{'user':f'system:serviceaccount:{env.namespace}:acp-demo-reader','groups':['system:serviceaccounts',f'system:serviceaccounts:{env.namespace}','system:authenticated'],'resourceAttributes':{'namespace':env.namespace,'verb':verb,'group':'','resource':'pods'}}}
                response=client.request('POST',f'{client.prefix}/{env.cluster}/apis/authorization.k8s.io/v1/subjectaccessreviews',json=body)
                require(response.get('status',{}).get('allowed',False)==expected, f'RBAC {verb} 预期 allowed={expected}')
                return f'Kubernetes authorizer 返回 allowed={expected}'
            check(result,'rbac/'+verb,permission)
    if 'jobs' in selection:
        def cronjob():
            actual = client.get_resource({'apiVersion':'batch/v1', 'kind':'CronJob', 'metadata':{'name':'acp-demo-cron', 'namespace':env.namespace}})
            if not actual.get('status',{}).get('lastSuccessfulTime'):
                result.append({'name':'jobs/cronjob-first-execution','status':'BLOCKED','detail':'CronJob 已创建，尚未观察到调度执行成功，需等待下一个计划时间'})
                return None
            return 'CronJob 调度执行成功，lastSuccessfulTime=' + actual['status']['lastSuccessfulTime']
        detail = cronjob()
        if detail:
            result.append({'name':'jobs/cronjob-first-execution','status':'PASS','detail':detail})
    if 'observability' in selection:
        def logs():
            items=ready_pods(client,env,'observability')
            require(bool(items),'可观测性 Pod 未就绪')
            text=client.request_text(f'{client.prefix}/{env.cluster}/api/v1/namespaces/{env.namespace}/pods/{items[0]["metadata"]["name"]}/log?tailLines=10')
            require('acp-demo-http-ready' in text,'未发现 Demo 启动日志')
            return '读取到 Demo 启动日志'
        def events():
            items=client.list_resources('v1','Event',env.namespace)
            owned={p['metadata']['uid'] for p in pods(client,env,'observability')}
            found=[x for x in items if x.get('involvedObject',{}).get('uid') in owned]
            require(bool(found),'未读到 Demo Pod 事件')
            return '读取到 '+', '.join(sorted({x.get('reason','') for x in found}))
        check(result,'observability/logs',logs)
        check(result,'observability/events',events)
        check(result,'observability/application-metrics',lambda: require('acp_demo_up 1' in service_text(client,env,'acp-demo-observe','metrics'),'应用指标不符合预期'))
        check(result,'observability/pod-cpu-memory',lambda: client.probe(f'{client.prefix}/{env.cluster}/apis/metrics.k8s.io/v1beta1/namespaces/{env.namespace}/pods') and '已读取 Pod CPU/内存指标')
    if not exercise:
        for demo in ['web-basic','release-rollback','network-policy','stateful-storage','hpa']:
            if demo in selection:
                result.append({'name':demo+'/exercise','status':'BLOCKED','detail':'需使用 verify --exercise 执行副本变更、重建、发布回滚或探测任务等行为验证'})
        return result
    if 'web-basic' in selection:
        deployment=next(item for item in DEMO_CATALOG['web-basic'].build(env) if item.get('kind') == 'Deployment')
        def self_heal():
            wait_until(client,env,lambda: bool(ready_pods(client,env,'web-basic')))
            original=ready_pods(client,env,'web-basic')[0]
            uid=original['metadata']['uid']
            original['apiVersion']='v1'; original['kind']='Pod'
            client.delete_resource(original)
            wait_until(client,env,lambda: any(p['metadata']['uid']!=uid for p in ready_pods(client,env,'web-basic')))
            return '删除受管 Pod 后新 UID 的 Pod 就绪'
        def replicas():
            expanded=copy.deepcopy(deployment); expanded['spec']['replicas']=2
            try:
                client.apply_resource(expanded)
                wait_until(client,env,lambda: len(ready_pods(client,env,'web-basic'))>=2)
            finally:
                client.apply_resource(deployment)
                wait_until(client,env,lambda: len(ready_pods(client,env,'web-basic'))==deployment['spec']['replicas'])
            return '临时扩容至 2 个副本后恢复配置副本数'
        check(result,'web-basic/self-heal',self_heal)
        check(result,'web-basic/replicas',replicas)
    if 'release-rollback' in selection:
        def rollout():
            baseline=next(item for item in DEMO_CATALOG['release-rollback'].build(env) if item.get('kind') == 'Deployment')
            updated=copy.deepcopy(baseline)
            updated['spec']['template']['spec']['containers'][0]['env']=[{'name':'DEMO_VERSION','value':'v2'}]
            def version_ready(version):
                actual=client.get_resource(baseline)
                from .engine import _status_ready
                return _status_ready(actual) and service_text(client,env,'acp-demo-release','version').strip()==version
            try:
                client.apply_resource(updated)
                wait_until(client,env,lambda:version_ready('v2'))
            finally:
                client.apply_resource(baseline)
                wait_until(client,env,lambda:version_ready('v1'))
            return '滚动更新 v1 → v2，恢复上一 Pod 模板后 HTTP 版本返回 v1'
        check(result,'release-rollback/v2-and-rollback',rollout)
    if 'network-policy' in selection:
        def network():
            service=client.get_resource({'apiVersion':'v1','kind':'Service','metadata':{'namespace':env.namespace,'name':'acp-demo-network'}})
            require(bool(ready_pods(client,env,'network-policy')),'网络策略目标 Pod 未就绪')
            ip=service['spec']['clusterIP']; suffix=uuid.uuid4().hex[:6]
            network_probe(client,env,'acp-probe-allow-'+suffix,True,ip)
            network_probe(client,env,'acp-probe-deny-'+suffix,False,ip)
            network_probe(client,env,'acp-probe-recheck-'+suffix,True,ip)
            return '允许来源成功，未授权来源阻断，随后允许来源再次成功'
        check(result,'network-policy/allow-deny',network)
    for demo in ['stateful-storage','hpa']:
        if demo in selection:
            result.append({'name':demo+'/exercise','status':'BLOCKED','detail':'当前执行器尚无该功能的完整行为验收器，资源创建不能替代持久化或扩缩容实测'})
    return result
