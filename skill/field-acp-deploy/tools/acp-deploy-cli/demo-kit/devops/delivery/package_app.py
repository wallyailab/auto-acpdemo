from pathlib import Path
import ast,os,py_compile,zipfile,hashlib
os.chdir('/work')
source=Path('src/release_app.py')
revision=Path('commit').read_text().strip()
version=next(ast.literal_eval(n.value) for n in ast.parse(source.read_text()).body if isinstance(n,ast.Assign) and isinstance(n.targets[0],ast.Name) and n.targets[0].id=='VERSION')
import re
if not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+',version):raise ValueError('invalid version')
Path('version').write_text(version)
py_compile.compile(str(source),'__main__.pyc',dfile='release_app.py',doraise=True,invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH)
with zipfile.ZipFile('app.zip','w') as archive:
    archive.writestr(zipfile.ZipInfo('__main__.pyc'),Path('__main__.pyc').read_bytes())
digest=hashlib.sha256(Path('app.zip').read_bytes()).hexdigest()
Path('sha256').write_text(digest)
print('Compiled',version,revision,digest)
