"""Write a local, owner-only login sheet for this temporary demo."""
from runtime import *
import yaml,tempfile
g=yaml.safe_load((d.job/f'global-values-{run}.yaml').read_text())
admin=g['global']['admin']
accounts=[('ACP','https://'+d.ip['GLOBAL']+'/console-acp/home',admin['username'],admin['password'])]
for label,node,port,user,name,key in [('GitLab','C',30083,'root','gitlab-root-password','password'),('SonarQube','A',30090,'admin','sonarqube-root-password','password'),('Nexus','A',30081,'admin','nexus-password','password'),('Harbor','B',30082,'admin','harbor-password','HARBOR_ADMIN_PASSWORD')]:
    pw=d.secret(name,key).decode()
    if not pw:raise ValueError(label)
    accounts.append((label,'http://'+d.ip[node]+':'+str(port)+'/',user,pw))
target=d.out/'登录信息.txt'
with tempfile.NamedTemporaryFile(mode='w',dir=d.out,encoding='utf-8',delete=False) as f:
    f.write('ACP 4.4.2 临时演示环境  '+run+'\n请勿投屏、转发或提交到版本库。仅限内网或 VPN。\n')
    for label,url,user,pw in accounts:
        f.write(f'\n{label}  {url}\n用户名  {user}\n密码    {pw}\n')
    f.write('\nTekton 使用 ACP 登录。项目 acp-demo-project，集群 workload-1，命名空间 acp-demo-workloads，流水线 delivery-live。\n')
os.chmod(f.name,0o600)
os.replace(f.name,target)
print(target,oct(target.stat().st_mode & 0o777),len(accounts))
