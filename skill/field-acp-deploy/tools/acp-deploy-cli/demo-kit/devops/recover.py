"""Retry a completed quick-create job only after Relay confirms full reclamation."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import datetime as dt,hashlib,json,os,re,secrets,subprocess as sp,sys,tempfile,time
from pathlib import Path
kit=Path(__file__).resolve().parent
base=kit.parents[1]
def gone(run):
    ledger=base/'global-orchestrator/jobs'/run/'instances-state.json'
    rows=json.loads(ledger.read_text())['instances']
    fp='sha256:'+hashlib.sha256(os.environ['CTYUN_RELAY_AK'].encode()).hexdigest()
    if not os.environ.get('CTYUN_RELAY_SK') or len(rows)!=5 or not all(
        i.get('runId')==run and i.get('creatorCredentialFingerprint')==fp and i.get('instanceID') for i in rows):
        raise ValueError('cannot confirm account and instance ownership')
    with tempfile.TemporaryDirectory() as temp:
        result=Path(temp)/'live.json'
        cmd=[sys.executable,'instance-manager/ctyun_instance_manager.py','list','--state-file',str(ledger),'--result-file',str(result),'--region-id',rows[0]['regionID']]
        for row in rows:cmd.extend(['--instance-id',row['instanceID']])
        sp.run(cmd,cwd=base,stdout=sp.DEVNULL,check=True)
        info=json.loads(result.read_text())
        return bool(info['responses']) and info['currentCount']==0 and info['instances']==[]
def run_once(old):
    if not re.fullmatch(r'quick-acp-\d{8}-\d{6}-[a-f0-9]{4}',old):raise ValueError(old)
    if not gone(old):raise SystemExit('Relay still lists nodes. No replacement created.')
    time.sleep(45)
    if not gone(old):raise SystemExit('Inconsistent Relay inventory. No replacement created.')
    new=dt.datetime.now().strftime('quick-acp-%Y%m%d-%H%M%S-')+secrets.token_hex(2)
    with (base/'global-orchestrator/jobs'/old/'replacement-id').open('x') as f:f.write(new)
    print('Replacement',new,flush=True)
    sp.run([sys.executable,kit/'demo.py','all',new],check=True)
if __name__=='__main__':run_once(sys.argv[1])
