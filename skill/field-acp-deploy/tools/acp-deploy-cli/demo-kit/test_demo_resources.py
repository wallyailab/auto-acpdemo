import importlib.util
from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest.mock import patch
import yaml
import demo_resources as res

KIT = res.KIT
sys.path.insert(0,str(res.ROOT/'skill/acp-container-demo-automation/scripts'))
from acp_demo.config import Environment
from acp_demo.catalog import _web_basic
spec = importlib.util.spec_from_file_location("db",KIT/"devops/templates/db.py")
db = importlib.util.module_from_spec(spec)
spec.loader.exec_module(db)


class Inputs(unittest.TestCase):
    def test_restore_whole_file(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d).resolve()
            f=root/'image.tar'
            f.write_bytes(b'example')
            dest=root/'demo/image.tar'
            index=root/'manifest.json'
            sha=res.digest(f)
            index.write_text(json.dumps(dict(version=res.BRANCH,files={f.name:dict(path=f.name,sha256=sha)})))
            args=(root,{f.name:(dest,sha)},res.digest(index))
            res.restore(*args)
            self.assertTrue(res.valid(dest,sha))
            f.write_bytes(b'incorrect')
            with self.assertRaises(ValueError):
                res.restore(*args)
            self.assertTrue(res.valid(dest,sha))

    def test_warm_and_empty_destinations_require_github(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"image.tar"
            for warm in (True,False):
                if warm:
                    path.write_bytes(b"old")
                    sha = res.digest(path)
                else:
                    path.unlink()
                with patch.dict(res.os.environ, ACP_DEMO_RESOURCE_DIR=tmp), \
                     patch.object(res,"targets",return_value={path.name:(path,sha)}), \
                     patch.object(res.subprocess,"run",side_effect=[None]*4+[OSError("offline")]) as run:
                    with self.assertRaisesRegex(OSError,"offline"):
                        res.ensure(profile="web")
                    self.assertIn(res.REPO,run.call_args_list[1].args[0])
                    self.assertIn("fetch",run.call_args.args[0])
                    self.assertIn(json.loads(res.LOCK.read_text())["commit"],run.call_args.args[0])
                    self.assertEqual(path.exists(),warm)

    def test_diagnostic_only(self):
        with patch.object(res.subprocess,'run',side_effect=AssertionError):
            res.ensure(check=True)
        self.assertEqual(len(res.targets()),8)
        self.assertEqual(len(res.targets("web")),2)
        self.assertEqual(len(res.targets("delivery")),6)
        self.assertFalse(set(res.targets("web")) & set(res.targets("delivery")))

    def test_ready_ci(self):
        from image_prep import CI,payload
        for ref,sha in CI.items():
            self.assertTrue(payload(ref,sha))
        pipeline=(KIT/"devops/delivery/pipeline.py").read_text()
        self.assertNotIn("pip install",pipeline)
        self.assertIn("localhost/acp-demo/python-ci:",pipeline)

    def test_data_services(self):
        objects=list(db.instances('fixture'))
        self.assertEqual([o['kind'] for o in objects],['postgresql','Redis','Redis'])
        self.assertEqual(objects[0]['spec']['postgresql']['version'],'16')
        self.assertEqual(len(objects[0]['spec']['databases']),3)
        for obj in objects[1:]:
            cfg=obj['spec']
            self.assertEqual((cfg['arch'],cfg['version'],cfg['persistentSize']),('sentinel','7.2','2Gi'))
        self.assertNotIn('docker.io',json.dumps(objects))
        self.assertTrue(db.ready({'status':{'PostgresClusterStatus':'Running'}}))
        self.assertFalse(db.ready({'status':{'phase':'Initializing'}}))

    def test_secret_binding(self):
        configs={app:yaml.safe_load((KIT/'devops/templates'/f'{app}.yaml').read_text()) for app in db.DATABASES}
        data={app:dict(password='fixture-password',host='primary',port='5432',username=app,database=name) for app,name in db.DATABASES.items()}
        for app in ['gitlab','harbor']:
            data[app+'-redis']=dict(address='a:26379,b:26379',masterName='demo',password='fixture-password')
        with patch.object(db,'secret') as write:
            db.bind(configs,data)
            self.assertEqual(write.call_count,5)
        self.assertNotIn('fixture-password',json.dumps(configs))
        self.assertEqual(configs['harbor']['spec']['helmValues']['database']['external']['sslmode'],'require')
        self.assertEqual(len(configs['gitlab']['spec']['helmValues']['global']['redis']['sentinels']),2)

    def test_web_proxy(self):
        env=Environment(dict(acp=dict(namespace='demo'),demos=dict(web_basic=dict(live_backend=True))),KIT)
        page,web,_=_web_basic(env)
        self.assertIn("fetch('/api/config'",page['data']['index.html'])
        cmd=web['spec']['template']['spec']['containers'][0]['command'][-1]
        self.assertIn('acp-demo-config.demo.svc.cluster.local',cmd)
        self.assertIn('/cgi-bin/config',cmd)
