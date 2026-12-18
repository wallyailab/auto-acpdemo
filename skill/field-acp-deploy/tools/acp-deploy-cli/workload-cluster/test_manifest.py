import tempfile
import unittest
from pathlib import Path
import workload_cluster as workload

class Redaction(unittest.TestCase):
    def test_no_key_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            plain=Path(tmp)/'raw.yaml'
            masked=Path(tmp)/'redacted.yaml'
            data=[{'data':dict(privateKey="fixture-private",registryPassword="fixture-registry")}]
            values=dict(output=dict(manifestFile=str(plain),redactedManifestFile=str(masked)))
            workload.write_outputs(values,{},data)
            self.assertFalse(plain.exists())
            self.assertNotIn('fixture-', masked.read_text())
            self.assertEqual(masked.stat().st_mode & 0o777,0o600)
            self.assertEqual(data[0]['data']['privateKey'],'fixture-private')
