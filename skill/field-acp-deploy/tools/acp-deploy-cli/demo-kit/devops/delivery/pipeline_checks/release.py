import json, tempfile, unittest
from pathlib import Path
import release_app as app
class ReleaseTest(unittest.TestCase):
    def test_platform_label(self):
        import subprocess,sys,delivery
        self.assertEqual(delivery.version(),'ACP 4.4.2')
        result=subprocess.check_output([sys.executable,'delivery.py'],text=True)
        self.assertEqual(result.strip(),delivery.version())
    def test_release(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / 'public'
            rev = '1234567890abcdef' * 2
            app.render(root,rev)
            self.assertEqual(json.loads((root/'version').read_text()),{'commit':rev,'version':app.VERSION})
            self.assertEqual((root/'healthz').read_text(),'ok')
            self.assertIn('v'+app.VERSION,(root/'index.html').read_text())
            self.assertIn(rev[:12],(root/'index.html').read_text())
    def test_escape_and_replace(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            app.render(root,'<script>')
            self.assertNotIn('<script>',(root/'index.html').read_text())
            app.render(root,'new-commit')
            self.assertIn('new-commit',(root/'index.html').read_text())
if __name__=='__main__':unittest.main()
