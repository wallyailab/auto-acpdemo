import unittest
from devops.pipeline import manifests

class TestJavaKit(unittest.TestCase):
    def setUp(self):
        self.pipeline,self.run=manifests('registry','http://git','harbor','worker','main')
        self.steps=self.pipeline['spec']['tasks'][0]['taskSpec']['steps']

    def test_render(self):
        self.assertEqual([v['csi']['driver'] for v in self.run["spec"]["workspaces"][1:-1]],['connectors-csi']*5)

    def test_version(self):
        self.assertIn('git -c safe.directory=',self.steps[0]['script'])
        self.assertIn('COMMIT=',self.steps[3]['script'])
        self.assertIn('app@$(cat digest)',self.steps[4]['script'])

    def test_isolation(self):
        self.assertEqual([s['workspaces'][1]['name'] for s in self.steps],['git','maven','sonarqube','harbor','k8s'])

    def test_scenario(self):
        self.assertEqual(self.run['spec']['taskRunTemplate']['serviceAccountName'],'java-ci')

    def test_catalog_paths(self):
        import yaml
        from devops.catalog import catalog
        files=catalog(self.pipeline,self.run)
        for kind,name in [('Task','java-delivery'),('Pipeline','java-board')]:
            prefix=f'{kind.lower()}/{name}/1.0/'
            item=yaml.safe_load(files[prefix+name+'.yaml'])
            self.assertEqual(item['metadata']['name'],name)
            self.assertEqual(item['metadata']['labels']['app.kubernetes.io/version'],'1.0')
            self.assertEqual(yaml.safe_load(files[prefix+'samples/run.yaml'])['kind'],kind+'Run')
        self.assertIn('taskSpec',self.pipeline['spec']['tasks'][0])
