import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(HERE),str(ROOT),str(ROOT/'platform-installer')]
import registry
import test_platform_install
import platform_install
from acp_deploy_common.series_plan import preflight

class RegistryTests(unittest.TestCase):
    def test_manifest(self):
        result = preflight('4.5.1')
        self.assertEqual(len(result['required']),8)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'bad.txt'
            names = Path(result['manifest']).read_text().splitlines()
            path.write_text('\n'.join(n for n in names if not n.startswith('mirror-registry')))
            with self.assertRaises(ValueError):
                preflight('4.5.1',path)

    def test_external_only(self):
        values = test_platform_install.BuildInstallerConfigTests().base_values()
        values['version']['acpVersion'] = '4.5.1'
        with self.assertRaises(ValueError):
            platform_install.build_installer_config(values,'',1)
        values['registry'] = {'domain':'192.0.2.15'}
        config = platform_install.build_installer_config(values,'',1)
        self.assertEqual(config['registry']['externalAddress'],'192.0.2.15')
        self.assertEqual(config['registry']['mode'],'mirror')
        self.assertEqual(config['registry']['endpoints'],['192.0.2.15'])
        self.assertNotIn('domain',config['registry'])

    @patch.object(registry,'run')
    def test_mismatched_disk_owner(self,run):
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder)/'ledger'
            p.write_text(json.dumps({'instances':[]}))
            with self.assertRaises(ValueError):
                registry.deploy({'paths':{'instanceStateFile':str(p)},'installerHost':{
                    'mirror':{'privateIP':'192.0.2.15','instanceID':'other'}}})
            run.assert_not_called()
