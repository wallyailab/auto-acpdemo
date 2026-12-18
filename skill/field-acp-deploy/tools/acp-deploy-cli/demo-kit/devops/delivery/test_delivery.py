import tempfile,subprocess,sys,os,unittest,shutil,zipfile,hashlib
from pathlib import Path
class DeliveryTests(unittest.TestCase):
    def test_zip(self):
        root=Path(__file__).resolve().parent
        with tempfile.TemporaryDirectory() as tmp:
            work=Path(tmp)
            (work/'src').mkdir()
            shutil.copyfile(root/'app.py',work/'src/release_app.py')
            (work/'commit').write_text('a'*40)
            code=(root/'package_app.py').read_text().replace("'/work'",repr(tmp))
            for _ in range(2):
                subprocess.run([sys.executable,'-c',code],check=True)
                h=hashlib.sha256((work/'app.zip').read_bytes()).hexdigest()
                self.assertEqual(h,(work/'sha256').read_text())
                self.assertEqual((work/'version').read_text(),'1.0.0')
                self.assertEqual(zipfile.ZipFile(work/'app.zip').namelist(),['__main__.pyc'])
                if _:self.assertEqual(h,old)
                old=h
    def test_web(self):
        import app
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            app.render(root,'abc123')
            self.assertIn('abc123',(root/'index.html').read_text())
            self.assertEqual('ok',(root/'healthz').read_text())
if __name__=='__main__':unittest.main()
