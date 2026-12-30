import unittest
from devops.pipeline import resources

class TestJavaKit(unittest.TestCase):
    def setUp(self):
        self.tasks,self.pipeline,self.run=resources('registry','http://git','harbor','worker','main')
        self.steps=[t['spec']['steps'][0] for t in self.tasks]

    def test_render(self):
        self.assertEqual([v['csi']['driver'] for v in self.run["spec"]["workspaces"][1:-1]],['connectors-csi']*5)

    def test_version(self):
        self.assertIn('git rev-parse HEAD',self.steps[0]['script'])
        self.assertIn('COMMIT=',self.steps[3]['script'])
        self.assertIn('set image',self.steps[4]['script'])

    def test_isolation(self):
        self.assertEqual([s['workspaces'][1]['name'] for s in [t['spec'] for t in self.tasks]],['git','maven','sonarqube','harbor','k8s'])

    def test_scenario(self):
        self.assertEqual(self.run['spec']['taskRunTemplate']['serviceAccountName'],'java-ci')

    def test_catalog_paths(self):
        import yaml
        from devops.catalog import catalog
        files=catalog(self.pipeline,self.run,self.tasks)
        for kind,name in [('Task',t['metadata']['name']) for t in self.tasks]+[('Pipeline','java-board')]:
            prefix=f'{kind.lower()}/{name}/1.0/'
            item=yaml.safe_load(files[prefix+name+'.yaml'])
            self.assertEqual(item['metadata']['name'],name)
            self.assertEqual(item['metadata']['labels']['app.kubernetes.io/version'],'1.0')
            self.assertEqual(yaml.safe_load(files[prefix+'samples/run.yaml'])['kind'],kind+'Run')
        self.assertEqual(self.pipeline['spec']['tasks'][0]['taskRef']['name'],'java-git-clone')
        for entry in item['spec']['tasks']:
            self.assertEqual(entry['taskRef']['resolver'],'hub')

    def test_editor_parameters_44_and_45(self):
        for external in (False,True):
            tasks,pipeline,run=resources('reg','git','harbor','node','main',external)
            graph=pipeline['spec']['tasks']
            self.assertEqual([t['name'] for t in graph],['git-clone','maven','sonarqube','buildah','kubectl'])
            self.assertEqual(len(tasks),5)
            self.assertEqual(len(pipeline['spec']['params']),7)
            self.assertIn('volumeClaimTemplate',run['spec']['workspaces'][0])
            for i,(node,task) in enumerate(zip(graph,tasks)):
                self.assertEqual(node['taskRef']['name'],task['metadata']['name'])
                self.assertEqual(node.get('runAfter',[]),[graph[i-1]['name']] if i else [])
                self.assertTrue(node['params'])
                self.assertEqual([p['name'] for p in node['params']],[p['name'] for p in task['spec']['params']])
                self.assertEqual('volumes' in task['spec'],external and i==3)
