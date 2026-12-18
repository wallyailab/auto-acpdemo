from pathlib import Path
import os,sys,yaml,subprocess,urllib3
out=Path(__file__).resolve().parent
root=out.parents[1]
scripts=root/'skill/acp-container-demo-automation/scripts'
sys.path.insert(0,str(scripts))
from acp_demo.client import HttpAcpClient
job=root/'skill/field-acp-deploy/tools/acp-deploy-cli/global-orchestrator/jobs'/"__RUN__"
g=yaml.safe_load((job/f'global-values-__RUN__.yaml').read_text())
admin=g['global']['admin']
config=yaml.safe_load((out/'env.offline.yaml').read_text())
config['acp']['endpoint']='https://'+g['installerHost']['ip']
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
if __name__=='__main__':
    if sys.argv[1]=='login':
        c=HttpAcpClient(dict(config['acp'],cluster='global'),username=admin['username'],password=admin['password'],timeout=35)
        print('Authenticated Global API',c.probe('/kubernetes/global/api/v1'))
    else:
        env=os.environ.copy()
        env.update(ACP_USERNAME=admin['username'],ACP_PASSWORD=admin['password'],PYTHONPATH=str(scripts))
        sys.exit(subprocess.call([sys.executable,'-m','acp_demo.cli',sys.argv[1],'--config',str(out/'env.yaml'),*sys.argv[2:]],env=env,cwd=out))
