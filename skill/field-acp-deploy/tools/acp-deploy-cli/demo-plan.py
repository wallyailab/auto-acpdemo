#!/usr/bin/env python3
"""Build a deterministic Demo plan from demo-catalog.yaml and 0/1 selection."""
import argparse, json, yaml
from pathlib import Path

def main():
    ap=argparse.ArgumentParser(); ap.add_argument('--catalog',required=True); ap.add_argument('--selection',required=True); ap.add_argument('--extensions-catalog',default=str(Path(__file__).parent/'cluster-extensions/catalog/extensions.yaml')); ap.add_argument('--project',default='acp-demo-project'); ap.add_argument('--namespace',default=''); ap.add_argument('--output',required=True); ap.add_argument('--container-only', action='store_true'); a=ap.parse_args()
    if not a.namespace:
        a.namespace=a.project
    catalog=yaml.safe_load(Path(a.catalog).read_text()); chosen=[]
    extensions=yaml.safe_load(Path(a.extensions_catalog).read_text()) if Path(a.extensions_catalog).exists() else {}
    known_dependencies = {item.get('key') for item in extensions.get('features', []) + extensions.get('components', []) if item.get('key')}
    module_keys = {}
    for module in catalog.get('modules', []):
        if 'file' in module:
            source = Path(a.catalog).resolve().parent / module['file']
            definition = yaml.safe_load(source.read_text())
            if definition['key'] != module['key']:
                raise ValueError('模块目录与配置不一致')
            module.update(definition)
        for demo in module.get('demos', []):
            if demo['key'] in module_keys:
                raise ValueError('重复 Demo ID ' + demo['key'])
            module_keys[demo['key']] = module['key']
    catalog_by_key = {demo['key']: demo for module in catalog.get('modules', []) for demo in module.get('demos', [])}
    rows=Path(a.selection).read_text().splitlines()
    for line in rows:
        if not line.startswith('| ') or line.startswith('|---'): continue
        c=[x.strip() for x in line.strip('|').split('|')]
        if len(c)!=5 or c[0] not in {'0','1'}: continue
        if c[0]=='1':
            key = next((k for k, value in catalog_by_key.items() if value.get('name') == c[2] or c[2] in value.get('aliases', [])), '')
            if a.container_only and module_keys.get(key) != 'container': continue
            record = catalog_by_key.get(key, {})
            execution = record.get('execution', {})
            chosen.append({'key': key, 'module':c[1], 'demo':record.get('name', c[2]), 'dependencies':record.get('dependencies', [x.strip() for x in c[3].split('、') if x.strip()]), 'acceptance':record.get('acceptance',c[4]) if key=='java-board' else c[4], 'execution':execution, 'executionSupported': bool(execution.get('workflow') or execution.get('demoIds')) and execution.get('status', 'implemented') not in {'planned', 'pending-template'}})
    selected_keys = {x.get('key') for x in chosen}
    auto_selected = []
    if {'service-exposure','gateway-routing'} & selected_keys and 'app-deploy' not in selected_keys and 'app-deploy' in catalog_by_key:
        record = catalog_by_key['app-deploy']
        auto_selected.append({'key': 'app-deploy', 'module': '容器', 'demo': record.get('name', '应用部署'), 'dependencies': record.get('dependencies', []), 'acceptance': record.get('acceptance', ''), 'execution': record.get('execution', {}), 'executionSupported': True, 'autoSelected': True, 'reason': 'service-exposure requires a managed application backend'})
    chosen.extend(auto_selected)
    for item in chosen:
        item['includes'] = catalog_by_key.get(item['key'], {}).get('includes', [])
    container_ids = list(dict.fromkeys(
        demo_id for item in chosen
        for demo_id in item['execution'].get('demoIds', [])
    ))
    unresolved = sorted({dep for x in chosen for dep in x['dependencies'] if dep not in catalog_by_key and dep not in known_dependencies and dep not in {'ctyun-ip-reservation', 'loadbalancer', 'storage-class','acp-storage-operator','local-storage-operator','csi-snapshot-operator','topolvm-operator','metallb','metrics-server'}})
    unsupported = sorted(x['key'] for x in chosen if not x['executionSupported'])
    plan={'project':a.project,'namespace':a.namespace,'selected':chosen,'containerDemoIds':container_ids,'dependencySet':sorted({d for x in chosen for d in x['dependencies']}),'unresolvedDependencies':unresolved,'unsupportedExecutions':unsupported,'executionStatus': 'BLOCKED' if unresolved or unsupported else 'READY'}
    if any(module_keys.get(item['key']) != 'container' for item in chosen):
        plan['modules'] = list(dict.fromkeys(module_keys.get(item['key']) for item in chosen))
        plan['moduleEntry'] = 'demo-kit/modules.py'
    plan['requiredChecks'] = [check for row in chosen for check in row['execution'].get('checks', [])]
    if chosen and not a.container_only:
        plan['scenarioOverrides']={'demoModules':[k for k in ('container','devops','servicemesh') if any(module_keys.get(item['key'])==k for item in chosen)]}
    if 'java-board' in selected_keys:
        plan['fullChecks']=[check for row in chosen for check in row['execution'].get('fullChecks',[])]
        plan['moduleNamespaces'] = {'devops': 'acp-java'}
        if 'container' in plan['modules']:
            plan['moduleNamespaces']['container'] = a.namespace

        else:
            plan['namespace'] = 'acp-java'
    if 'mesh-traffic' in selected_keys:
        plan.setdefault('moduleNamespaces', {})['servicemesh'] = 'acp-mesh'
        if 'container' in plan['modules']:
            plan['moduleNamespaces']['container'] = a.namespace
        elif 'devops' not in plan['modules']:
            plan['namespace'] = 'acp-mesh'
    if 'stateful-storage' in container_ids:
        plan['requiredChecks'].append('verify-storage')
    if any(row['execution'].get('workflow') == 'service-exposure' for row in chosen):
        plan['requiredChecks'].append('verify-network')
    if 'hpa' in container_ids:
        plan['requiredChecks'].append('verify-hpa')
    plan['deploymentStatus'] = 'NOT_RUN'
    Path(a.output).write_text(json.dumps(plan,ensure_ascii=False,indent=2)); print(json.dumps(plan,ensure_ascii=False,indent=2))
if __name__=='__main__': main()
