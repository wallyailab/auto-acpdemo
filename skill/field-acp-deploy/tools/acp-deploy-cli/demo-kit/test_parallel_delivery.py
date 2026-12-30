import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from unittest.mock import Mock, patch
import yaml

from devops import demo
from devops.workflow import graph, TOOLS
from scheduler import execute


class ParallelDelivery(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path=Path(temp.name)/'module-status.json'
        self.steps=graph()
        self.actions=dict.fromkeys(self.steps,lambda:None)

    def launch(self):
        return execute(self.steps,self.actions,self.path,'example',workers=6)

    def test_real_dispatch_map_overlap(self):
        c=Mock(container=True,run='example')
        overlap=threading.Barrier(2,timeout=3)
        db=threading.Barrier(3,timeout=3)
        tools=threading.Barrier(4,timeout=3)
        connectors=threading.Barrier(5,timeout=3)
        def container(*args):
            overlap.wait()
            return 'http://container.invalid/'
        def install(name):
            if name=='application-services-core':
                overlap.wait()
        c.ext.install.side_effect=install
        c.provision.side_effect=lambda *a: db.wait()
        c.service.side_effect=lambda name:tools.wait()
        c.connector.side_effect=lambda name:connectors.wait()
        c.deliver.return_value='http://java.invalid/'
        with patch.object(demo,'run_container',side_effect=container):
            self.actions=demo.actions(c,self.steps,False)
            rows=self.launch()['steps']
        self.assertEqual(rows['container.verify']['url'],'http://container.invalid/')
        self.assertEqual(rows['devops.delivery']['url'],'http://java.invalid/')
        self.assertEqual(c.ext.install.call_count,11)
        self.assertEqual(c.storage.call_count,1)
        self.assertEqual({args.args[0] for args in c.connector.call_args_list},set(TOOLS))
        for name,deps in self.steps.items():
            for d in deps:
                self.assertLessEqual(rows[d]['finished'], rows[name]['started'])

    def test_heavy_limits(self):
        for peak,expected in [(42,4),(85,2),(98,1)]:
            self.assertEqual(demo.heavy_limit(f"  cpu  300m ({peak}%)  900m (200%)"),expected)
        self.assertEqual(demo.heavy_limit(""),1)
        steps={'ext.one':[], 'ext.two':[]}
        result=execute(steps,dict.fromkeys(steps,lambda:None),self.path,'example',capacity=lambda:1)
        self.assertLessEqual(result['steps']['ext.one']['finished'],result['steps']['ext.two']['started'])

    def test_redis_isolation(self):
        self.actions['redis.gitlab']=Mock(side_effect=RuntimeError('failure'))
        with self.assertRaisesRegex(RuntimeError,'redis.gitlab'):
            self.launch()
        result=json.loads(self.path.read_text())
        for name in ['harbor','nexus','sonarqube','container.verify','connector.harbor']:
            self.assertEqual(result['steps'][name]['status'],'PASS')
        for name in ['gitlab','connector.git','devops.delivery','catalog']:
            self.assertEqual(result['steps'][name]['status'],'BLOCKED')

    def test_container_failure_does_not_cancel_java_on_ready_storage(self):
        self.actions['container.verify']=Mock(side_effect=RuntimeError('failure'))
        with self.assertRaisesRegex(RuntimeError,'container.verify'):
            self.launch()
        self.assertEqual(json.loads(self.path.read_text())['steps']['devops.delivery']['status'],'PASS')

    def test_no_implicit_container(self):
        c=Mock(container=False)
        self.assertNotIn('container.verify',demo.actions(c,graph(False),False))
        self.assertEqual(set(demo.actions(c,graph(False),False)),set(graph(False)))

    def test_bounded_extensions(self):
        lock=threading.Lock()
        gate=threading.Barrier(2,timeout=3)
        counts=[0,0]
        def stage():
            with lock:
                counts[0]+=1
                counts[1]=max(counts)
            gate.wait()
            with lock:
                counts[0]-=1
        steps={'ext.'+str(i):[] for i in range(8)}
        execute(steps,dict.fromkeys(steps,stage),self.path,'example',workers=6,extension_limit=2)
        self.assertEqual(counts[1],2)

    def test_embedded_scripts(self):
        compile(demo.remote_source(),'tools','exec')
        compile(demo.source('services/database')+(demo.HERE/'provision.py').read_text(),'database','exec')
        cluster=object.__new__(demo.Cluster)
        cluster.workers=['192.0.2.'+str(i) for i in range(1,5)]
        cluster.git='http://git.invalid'
        cluster.harbor='registry.invalid'
        cluster.nexus='http://maven.invalid'
        cluster.sonar='http://sonar.invalid'
        cluster.tasks,cluster.pipeline,cluster.runobj=demo.resources('registry',cluster.git,cluster.harbor,'node','main')
        cluster.ssh=Mock()
        cluster.python=lambda code,data:compile(code,'remote','exec')
        cluster.folder=self.path.parent
        cluster.attempt="test"
        cluster.run="test"
        cluster.python=lambda code,data:compile(code,'remote','exec') and '{"commit":"test"}'
        cluster.publish()
        for tool in TOOLS:
            cluster.connector(tool)
        cluster.provision=Mock()
        for app in demo.APPS:
            cluster.service(app)
            cfg=cluster.provision.call_args.args[-1]
            self.assertNotIn('__A__',yaml.safe_dump(cfg))
            self.assertEqual(cfg['metadata']['namespace'],'acp-java')

    def test_recovery_releases_only_verified_dependencies(self):
        graph={"inventory":[],"ext.x":["inventory"],"delivery":["ext.x"]}
        deliver=Mock()
        ops={"inventory":lambda:None,"ext.x":Mock(side_effect=ValueError()),"delivery":deliver}
        for error in (True,False):
            verify=Mock(side_effect=RuntimeError() if error else None)
            if error:
                with self.assertRaises(RuntimeError):
                    execute(graph,ops,self.path,"run",recover={"ext.x":verify})
                deliver.assert_not_called()
            else:
                result=execute(graph,ops,self.path,"run",recover={"ext.x":verify})
                self.assertEqual(result["status"],"PASS")
                self.assertEqual(result["steps"]["ext.x"]["firstFailure"]["errorType"],"ValueError")
                deliver.assert_called_once()
            verify.assert_called_once()

    def test_stale_catalog_requires_pinned_archive(self):
        import package_guard as g
        for name in ("rds-operator","artifacthub-shim"):
            product={"status":{"artifacts":[{"name":name,"channels":[{"tag":"v0.1"}]}]}}
            spec={name:dict(pinnedDevOps=True)}
            self.assertEqual(g.package_actions([name],product,[],[],specs=spec)[name],"upload")
            with self.assertRaises(ValueError):
                g.package_actions([name],product,[],[])
            with self.assertRaises(ValueError):
                g.package_actions([name],product,[],[{"metadata":{"name":name+".v0.1"},
                    "status":{"phase":"Succeeded"}}],specs={name:dict(pinnedDevOps=True,plugin=False)})

    def test_nexus_default_empty_url_still_checks_port(self):
        from devops import provision
        spec={"helmValues":{"statefulset":{"nodeSelector":{"kubernetes.io/hostname":"node"}},
                            "service":{"nexus":{"nodePort":30081}}}}
        live=json.loads(json.dumps(spec))
        live["externalURL"]=""
        with patch.object(provision,"get",return_value={"spec":live},create=True), patch.object(
                provision,"password",create=True),patch.object(provision,"wait_until") as wait:
            provision.service("nexus",{"kind":"Nexus","spec":spec})
            wait.assert_called_once()
            live["helmValues"]["service"]["nexus"]["nodePort"]=30082
            with self.assertRaisesRegex(RuntimeError,"地址冲突"):
                provision.service("nexus",{"kind":"Nexus","spec":spec})

    def test_sonar_waits_for_authenticated_api(self):
        c=Mock(sonar="example")
        c.python.return_value="yes"
        demo.Cluster.analyzer(c)
        script=c.python.call_args.args[0]
        with patch("requests.Session") as session, patch("subprocess.check_output",
                return_value=b'{"data":{"password":"eA=="}}'),patch("time.sleep"),patch("sys.stdin") as stdin:
            stdin.read.return_value='"example"'
            ok=Mock(status_code=200)
            ok.json.return_value={"languages":[{"key":"java"}]}
            request=session.return_value.request
            request.side_effect=[Mock(status_code=401),ok]
            exec(script,{"__name__":"probe"})
            self.assertEqual(request.call_count,2)

    def test_status_uses_journal(self):
        folder=self.path.parent
        job=folder/'global-orchestrator/jobs/example'
        job.mkdir(parents=True)
        (job/'spec.yaml').write_text('scenarioKey: quick-create-democluster\nacpVersion: 4.4.2')
        with patch.object(demo,'CLI',folder),patch.object(demo,'Cluster') as cluster:
            demo.deploy('example',status=True)
            cluster.assert_not_called()
