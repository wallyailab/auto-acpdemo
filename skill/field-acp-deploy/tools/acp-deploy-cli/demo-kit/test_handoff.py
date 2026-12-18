import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
import handoff


class HandoffTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        (self.folder / 'env.yaml').write_text(
            'acp: {endpoint: https://example.test, project: sample, cluster: w1, namespace: ns}\n')
        self.node = '192.0.2.4'

    def render(self, accepted=True, valid=()):
        def conditions(*names):
            return [{'type': name, 'status': 'True'} for name in names]
        parent = dict(parentRef=dict(name='acp-demo-gateway'),
                      conditions=conditions('Accepted', 'ResolvedRefs') if accepted else [])
        gw = dict(conditions=conditions('Programmed'), addresses=[{'value': '192.0.2.7'}])
        def svc(port):
            return dict(spec=dict(ports=[dict(port=80, nodePort=port)]))
        def master(cmd, quiet):
            if ' gateway ' in cmd:
                return json.dumps(dict(status=gw))
            if ' httproute ' in cmd:
                return json.dumps(dict(status=dict(parents=[parent])))
            if ' -l ' in cmd:
                return json.dumps(dict(items=[svc(32081)]))
            return json.dumps(svc(32088))
        with patch.object(handoff, 'web_ok', side_effect=lambda url: url in valid):
            handoff.container(self.folder, master, self.node, 'ns', '已部署')
        return (self.folder / 'container-access.md').read_text()

    def test_page_identity(self):
        client = Mock()
        def response(data):
            from io import BytesIO
            return BytesIO(data)
        with patch.object(handoff, 'build_opener', return_value=client):
            for page, ok in [(b'ALAUDA CONTAINER PLATFORM', True), (b'other page', False)]:
                client.open.side_effect = [response(b'ok\n'), response(page)]
                self.assertEqual(handoff.web_ok('http://example.test/'), ok)

    def test_external(self):
        text = self.render(valid=['http://192.0.2.7/'])
        self.assertEqual(text.strip(), '容器应用 [http://192.0.2.7/](http://192.0.2.7/)')

    def test_proxy(self):
        text = self.render(valid=['http://192.0.2.4:32081/'])
        self.assertEqual(text.strip(), '容器应用 [http://192.0.2.4:32081/](http://192.0.2.4:32081/)')

    def test_direct_only(self):
        text = self.render(False, ['http://192.0.2.4:32088/'])
        self.assertEqual(text.strip(), '容器应用 [http://192.0.2.4:32088/](http://192.0.2.4:32088/)')

    def test_no_access(self):
        self.assertIn('暂无已验证', self.render())

    def test_release(self):
        proof = dict(run='delivery-abc', version='2.1.0', commit='a'*40,
                     url='http://192.0.2.4:32101/', proof=['private-build-log'])
        handoff.devops(self.folder, {'C': self.node}, proof)
        text = (self.folder / 'devops-access.md').read_text()
        self.assertEqual(text.strip(), 'DevOps 应用 [http://192.0.2.4:32101/](http://192.0.2.4:32101/)')
