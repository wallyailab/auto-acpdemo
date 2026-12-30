import json, sys, threading, time, unittest, tempfile
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from devops.workflow import graph
from scheduler import execute
from run_progress import write, read, stage_rows, milestones
from transfer import slot

class Combo45(unittest.TestCase):
    def test_parallel_delivery45(self):
        for version in ("4.4.1","4.4.2","4.5.1","4.5.2"):
            with self.subTest(version=version):
                self.check_parallel(version)

    def check_parallel(self, version):
        from modules import plan
        from acp_deploy_common.scenario_policy import resolve
        spec=resolve(dict(acpVersion=version))
        self.assertEqual(spec["demoModules"], ["container","devops"] + (["servicemesh"] if version != "4.5.1" else []))
        self.assertEqual(resolve(dict(acpVersion=version,demoModules=["container"]))["demoModules"],["container"])
        steps=plan(",".join(spec["demoModules"]),version)["steps"]
        barrier=threading.Barrier(2,timeout=4)
        operations=dict.fromkeys(steps,lambda:None)
        operations['container.verify']=lambda: (barrier.wait(), 'http://container.invalid/')[1]
        operations['inventory']=lambda: (barrier.wait(), None)[1]
        self.assertIn('storage',steps['postgres'])
        self.assertNotIn('container.verify',steps['ext.tektoncd-operator'])
        with tempfile.TemporaryDirectory() as tmp:
            result=execute(steps,operations,Path(tmp)/'modules.json','example',workers=6)
            self.assertEqual(result['status'],'PASS')

    def test_push_ceiling(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            def push(i):
                with slot(folder,str(i)):
                    time.sleep(.1)
            with ThreadPoolExecutor(4) as pool:
                list(pool.map(push,range(4)))
            pushes=[row for row in map(json.loads,(folder/'operations.jsonl').read_text().splitlines()) if row['activity']=='push']
            self.assertEqual(len(pushes),4)
            self.assertEqual(max(sum(r['started']<=s['started']<r['finished'] for r in pushes) for s in pushes),2)

    def test_early_web_and_elapsed(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            write(folder/'web-ready.json',dict(run=folder.name,status='PASS',url='http://192.0.2.1/'))
            self.assertIn('web-ready',milestones(folder))
            write(folder/'acceptance.json',dict(started='2026-01-01T00:00:00Z',status='RUNNING'))
            state={'stages':{'deploy-demo':dict(status='running',startedAt='2026-01-01T00:20:00Z')}}
            row=stage_rows(folder,state,'2026-01-01T00:21:00Z')['deploy-demo']
            self.assertEqual((row['seconds'],row['attemptSeconds']),(1260,60))
