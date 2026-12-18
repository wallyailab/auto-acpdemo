import json
from pathlib import Path
import tempfile
import threading
import unittest

from modules import plan
from scheduler import execute, validate
from devops.workflow import graph


class ModuleTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.report = Path(folder.name)/'report.json'

    def test_concurrency(self):
        steps = graph(apps_only=True)
        barrier = threading.Barrier(3, timeout=3)
        actions = {k: barrier.wait for k in steps}
        actions['shared.workspace'] = lambda: None
        self.assertEqual(execute(steps, actions, self.report, 'test')['status'], 'PASS')

    def test_failure_isolation(self):
        steps = graph()
        actions = dict.fromkeys(steps, lambda: None)
        def fail():
            raise ValueError('unavailable')
        actions['ext.postgres-operator'] = fail
        with self.assertRaisesRegex(RuntimeError, 'postgres'):
            execute(steps, actions, self.report, 'test')
        rows = json.loads(self.report.read_text())['steps']
        self.assertEqual(rows['container.verify']['status'], 'PASS')
        self.assertEqual(rows['devops.delivery']['status'], 'BLOCKED')
        self.assertEqual(rows['ext.postgres-operator']['status'], 'FAILED')

    def test_invalid(self):
        for steps in ({'a':['b']}, {'a':['b'],'b':['a']}):
            with self.assertRaises(ValueError):
                validate(steps)

    def test_catalog(self):
        import demo
        self.assertEqual({k[4:] for k in graph() if k.startswith('ext.')}, set(demo.check_packages()))
        for key in ('ai','servicemesh','container,ai'):
            self.assertEqual(plan(key,'4.4.2')['status'],'BLOCKED')
        self.assertEqual(plan('container','4.4.2')['scenario'],'quick-create-democluster')
        self.assertEqual(plan('container,devops','4.4.2')['steps'],graph())
        steps = plan('devops','4.4.2')['steps']
        self.assertIn('container.backend',steps)
        self.assertNotIn('container.apps',steps)
        self.assertNotIn('ext.metallb',steps)
