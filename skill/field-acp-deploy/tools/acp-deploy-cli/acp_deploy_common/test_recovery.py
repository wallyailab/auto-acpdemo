import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError
from acp_deploy_common.recovery import capacity, latest, durations
from acp_deploy_common.verify import check_installer_progress


class Recovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.job = Path(tmp.name)
        self.values = self.job / 'values.yaml'
        self.values.touch()
        self.endpoint = 'http://192.0.2.1:8080'
        self.access = dict(applyMode='ssh',host={'ip':'192.0.2.1'})
        self.result = self.job/'platform-install-result.json'
        self.data = dict(tool='platform-installer', valuesFile=str(self.values), endpoint=self.endpoint,
                         stage='install', status='success', wait=True, generatedAt='2026-01-01T00:10:00Z',
                         progress=dict(status='Success',consoleStatus=200,
                                       inferredFrom='installer-shutdown-after-console-ready'))
        (self.job/'platform-install-state.json').write_text(json.dumps(dict(
            tool='platform-installer',valuesFile=str(self.values),
            stages=dict(postConfig=dict(status='success',startedAt='2026-01-01T00:00:00Z')))))
        self.lines = ['2026-01-01T00:01:%02d.123456789Z stdout F '%i + json.dumps(dict(
            logger='cpaas-installer', msg=f"{i}.{'End' if i==12 else 'Step'} [Success]")) for i in range(13)]

    def replay(self, exc=ConnectionRefusedError()):
        self.result.write_text(json.dumps(self.data))
        with patch('acp_deploy_common.verify.urllib.request.urlopen',side_effect=URLError(exc)),              patch('acp_deploy_common.verify.run_checked') as ssh:
            ssh.return_value.stdout='\n'.join(self.lines)
            return check_installer_progress(self.endpoint,10,True,self.result,str(self.values),self.access)

    def test_verified_log(self):
        self.assertEqual(self.replay()['source'],'installer-log')

    def test_missing_step(self):
        self.lines.pop(6)
        with self.assertRaises(ValueError): self.replay()

    def test_stale_log(self):
        self.lines=[x.replace('2026','2025') for x in self.lines]
        with self.assertRaises(ValueError): self.replay()

    def test_wrong_target(self):
        self.access['host']['ip']='192.0.2.2'
        with self.assertRaises(ValueError): self.replay()

    def test_timeout_not_evidence(self):
        with self.assertRaises(RuntimeError): self.replay(TimeoutError())

    def test_failed_step(self):
        self.lines[5]=self.lines[5].replace('[Success]','[Failed]')
        with self.assertRaises(ValueError): self.replay()

    def test_wrong_values(self):
        self.data['valuesFile']='other'
        with self.assertRaises(ValueError): self.replay()

    def test_latest(self):
        for i,status in enumerate(('running','success')):
            d=self.job/str(i);d.mkdir()
            (d/'job-state.json').write_text(json.dumps(dict(runId=str(i),status=status,createdAt=str(i))))
        self.assertEqual(latest(self.job),'0')

    def test_capacity(self):
        limits=dict(maxCpu=48,maxMemoryGiB=96,maxDiskGiB=600)
        spec=dict(maxCpu=44,maxMemoryGiB=88,maxDiskGiB=600)
        capacity([],spec,limits)
        with self.assertRaises(ValueError):
            capacity([dict(flavor=dict(flavorCPU=2,flavorRAM=4096))],spec,limits)

    def test_overlap(self):
        self.result.write_text(json.dumps(self.data))
        proof=dict(source='installer-log',completedAt='2026-01-01T00:05:00Z')
        (self.job/'global-state.json').write_text(json.dumps(dict(stages=dict(
            verify=dict(result=dict(checks=[proof]))))))
        (self.job/'events.jsonl').write_text('\n'.join(json.dumps(dict(type=k,time=t)) for k,t in [
            ('worker_failed','2026-01-01T00:08:00Z'),('worker_started','2026-01-01T00:11:00Z')]))
        state=dict(createdAt='2026-01-01T00:00:00Z',status='success',finishedAt='2026-01-01T00:12:00Z')
        self.assertEqual(durations(self.job,state,None)['effectiveSeconds'],360)
