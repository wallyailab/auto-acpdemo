from ipaddress import IPv4Address

def external(job,values,rows):
    node,=[r for r in rows if r['groupKey']=='global-registry']
    host=str(IPv4Address(node['privateIP']))
    mirror=values['installerHost']['mirror']
    reg=values['global']['registry']
    if (host!=reg['domain'] or host!=mirror['privateIP'] or
            node['instanceID']!=mirror['instanceID'] or
            any(r is not node and r['privateIP']==host for r in rows)):
        raise ValueError('独立仓库与本轮实例不匹配')
    password=(job/'registry-password').read_text().strip()
    if not password or not reg['username']:
        raise ValueError('缺少独立仓库认证')
    return host,(reg['username'],password)
