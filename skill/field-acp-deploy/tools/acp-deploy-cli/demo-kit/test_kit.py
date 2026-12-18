import importlib.util,json,sys,tempfile,unittest,yaml
from pathlib import Path
from types import SimpleNamespace
import demo as d
class TestKit(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d.job=Path(tmp.name)
        d.out=d.job/'output'
        d.run='quick-acp-20261214-123456-cafe'
        d.ip={}
        d.args=SimpleNamespace(vip=None)
        (d.job/'spec.yaml').write_text((d.kit/'templates/scenario.yaml').read_text().replace('__RUN__',d.run))
        rows=[dict(groupKey=n,privateIP='192.0.2.'+str(i),lifecycle='running') for i,n in enumerate(['global-master','workload-master']+['workload-worker']*3,1)]
        (d.job/'instances-state.json').write_text(json.dumps(dict(instances=rows)))
    def test_render(self):
        d.render()
        self.assertEqual(d.ip['C'],'192.0.2.5')
        self.assertNotIn('IPAddressPool',(d.out/'exposure.yaml').read_text())
        extensions={}
        for path in d.out.glob('values-*.yaml'):
            values=yaml.safe_load(path.read_text())
            ext=values['extensions']
            item,=ext['plugins']+ext['operators']
            extensions[item['name']]=item['targetCluster']
        self.assertEqual(set(extensions),set(d.check_packages()))
        self.assertEqual(extensions['application-services-core'],'global')
        for name in ['rds-operator','postgres-operator','redis-operator']:
            self.assertEqual(extensions[name],'workload-1')
        self.assertEqual(len(yaml.safe_load((d.out/'env.yaml').read_text())['demos']['selected']),9)
        for file in d.out.iterdir():
            if file.is_file():self.assertNotIn('198.51.100.',file.read_text())
        d.args.vip='192.0.2.6'
        d.render()
        self.assertIn('192.0.2.6/32',(d.out/'exposure.yaml').read_text())
    def test_version(self):
        (d.job/'spec.yaml').write_text('acpVersion: 4.4.1')
        with self.assertRaises(ValueError):d.render()
    def test_duplicate(self):
        d.args.vip='192.0.2.3'
        with self.assertRaises(ValueError):d.render()
    def test_scenario(self):
        spec=importlib.util.spec_from_file_location('deployment_job_manager',d.base/'deployment-job/deployment_job_manager.py')
        m=importlib.util.module_from_spec(spec)
        sys.modules[spec.name]=m
        spec.loader.exec_module(m)
        m.inspect_scenario_spec(d.job/'spec.yaml',d.run)
if __name__=='__main__':unittest.main()
