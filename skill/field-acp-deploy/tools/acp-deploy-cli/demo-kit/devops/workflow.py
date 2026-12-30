"""Shared plan for modules.py and the live runner."""
from pathlib import Path
import yaml

APPS = ('nexus', 'gitlab', 'harbor', 'sonarqube')
TOOLS = {'git':'gitlab', 'harbor':'harbor', 'maven':'nexus', 'sonarqube':'sonarqube', 'k8s':'workspace'}


def graph(container=True, version='4.4.2'):
    components = yaml.safe_load((Path(__file__).resolve().parents[2]/'series/4.5/devops.yaml' if version.startswith('4.5.') else Path(__file__).with_name('packages-'+version+'.yaml')).read_text())['manifestComponents']
    # Prioritize runnable consumers before queuing the remaining packages.
    result = {'container.verify': []} if container else {}
    result.update({'workspace': [], 'inventory': [], 'storage':['workspace']})
    result['postgres'] = ['storage','ext.rds-operator','ext.postgres-operator','ext.application-services-core']
    for app in ('gitlab','harbor'):
        result['redis.'+app] = ['storage','ext.rds-operator','ext.redis-operator','ext.application-services-core']
    for app in APPS:
        deps = ['workspace','ext.'+app+'-ce-operator']
        if app != 'nexus':
            deps.append('postgres')
        if app in ('gitlab','harbor'):
            deps.append('redis.'+app)
        result[app] = deps
    result['java.analyzer'] = ['nexus','sonarqube']
    for tool, app in TOOLS.items():
        result['connector.'+tool] = ['ext.connectors-operator', 'java.analyzer' if tool=='sonarqube' else app]
    result['connectors'] = ['connector.'+k for k in TOOLS]
    result['registry'] = ['harbor']
    result['devops.delivery'] = ['connectors','registry','ext.tektoncd-operator','storage']
    result['catalog'] = ['gitlab','ext.artifacthub-shim','ext.tektoncd-operator']
    for name in components:
        result['ext.'+name] = ['inventory']
    return result
