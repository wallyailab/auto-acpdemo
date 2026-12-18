"""Short, credential-free handoffs for the 4.4.2 replay kit."""
import ipaddress
import json
import subprocess
from http.client import HTTPException
from urllib.request import ProxyHandler, HTTPRedirectHandler, build_opener



class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def web_ok(url):
    client = build_opener(ProxyHandler({}), NoRedirect())
    try:
        def read(path):
            with client.open(url + path, timeout=4) as response:
                return response.read(65536)
        return read('healthz').strip() == b'ok' and b'ALAUDA CONTAINER PLATFORM' in read('')
    except (OSError, HTTPException):
        return False


def publish(folder, kind, name, url):
    link = f"[{url}]({url})" if url else "暂无已验证的访问入口"
    text = f"{name} {link}\n"
    (folder / f'{kind}-access.md').write_text(text)
    print(text, end="")


def devops(folder, nodes, evidence):
    publish(folder, 'devops', 'DevOps 应用', evidence['url'])


def ready(obj, condition):
    return any(c['type'] == condition and c['status'] == 'True'
               for c in obj.get('conditions', []))


def gateway(get, node, ns):
    gw = get(f'-n {ns} gateway acp-demo-gateway')['status']
    route = get(f'-n {ns} httproute acp-demo-route')['status']
    if not ready(gw, 'Programmed') or not any(
            p['parentRef']['name'] == 'acp-demo-gateway' and ready(p, 'Accepted')
            and ready(p, 'ResolvedRefs') for p in route.get('parents', [])):
        return '未就绪，请检查 Gateway 和 HTTPRoute 状态', None
    for addr in gw.get('addresses', []):
        if addr.get('type', 'IPAddress') == 'IPAddress':
            url = f"http://{ipaddress.IPv4Address(addr['value'])}/"
            if web_ok(url):
                return f'[Gateway 外部地址]({url})', url
    services = get('-n envoy-gateway-operator svc -l '
                   'gateway.envoyproxy.io/owning-gateway-name=acp-demo-gateway,'
                   f'gateway.envoyproxy.io/owning-gateway-namespace={ns}')
    for svc in services['items']:
        for port in svc['spec']['ports']:
            if port['port'] == 80 and port.get('nodePort'):
                url = f"http://{node}:{int(port['nodePort'])}/"
                if web_ok(url):
                    return f'[Gateway 代理 NodePort]({url})', url
    return '未找到可通过 HTTP 验证的网关地址', None


def container(folder, master, node, ns, status):
    def get(resource):
        return json.loads(master('kubectl get ' + resource + ' -o json', quiet=True))
    errors = (subprocess.SubprocessError, OSError, ValueError, KeyError, TypeError, StopIteration)
    try:
        _, url = gateway(get, node, ns)
    except errors:
        url = None
    if not url:
        try:
            ports = get(f'-n {ns} svc acp-demo-web')['spec']['ports']
            port = next(p['nodePort'] for p in ports if p['port'] == 80 and p.get('nodePort'))
            address = f'http://{node}:{int(port)}/'
            if web_ok(address):
                url = address
        except errors:
            pass
    publish(folder, 'container', '容器应用', url)
