"""Version-pinned Task preview repair for the demo console's ephemeral plugin cache."""
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import uuid

ORIGINAL = 'ac9d9f0de57c6e2c923b775af8f1c9dfcfcf8d0fed71731faf2355cba5cb88ab'
PATCHED = 'b2151710b60eb2839423b6500218509bfb457609ebd5ade73a00f63149be2ea8'
MARKER = br'e.\u0275\u0275ProvidersFeature([Fn.$]),'
BUNDLE = 'frontend-plugins/service/__federation_expose_Routes.4a7c8793a28d03a3.js'


def digest(data):
    return hashlib.sha256(data).hexdigest()


def change(path, mode):
    if path.resolve() != path or mode not in ('check', 'apply', 'rollback'):
        raise ValueError('Unexpected target or mode')
    st = path.stat()
    data = path.read_bytes()
    before = digest(data)
    if before not in (ORIGINAL, PATCHED):
        return 'unsupported'
    if mode == 'check' or (mode == 'apply') == (before == PATCHED):
        return 'patched' if before == PATCHED else 'original'
    pos = data.index(b'features:[', data.index(b'selectors:[["pipeline-detail-info"]]')) + 10
    out = data[:pos] + (MARKER + data[pos:] if mode == 'apply' else data[pos+len(MARKER):])
    if digest(out) != (PATCHED if mode == 'apply' else ORIGINAL):
        raise ValueError('Unexpected output hash')
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        try:
            tmp.write(out)
            tmp.flush()
            os.fchown(tmp.fileno(), st.st_uid, st.st_gid)
            os.fchmod(tmp.fileno(), st.st_mode & 0o777)
            os.fsync(tmp.fileno())
            if path.stat().st_ino != st.st_ino or digest(path.read_bytes()) != before:
                raise RuntimeError('Bundle changed concurrently')
            os.replace(tmp.name, path)
        finally:
            if os.path.exists(tmp.name):
                os.unlink(tmp.name)
    return 'patched' if mode == 'apply' else 'original'


def on_node(uid, mode):
    base = Path('/var/lib/kubelet/pods') / str(uuid.UUID(uid)) / 'volumes/kubernetes.io~empty-dir/shared/store/loaded'
    files = list(base.glob('*/alauda-pipelines/pipeline-v2-frontend:*/sha256:*/' + BUNDLE))
    return change(files[0], mode) if len(files) == 1 else 'no-match'


def reconcile(cluster, mode='apply'):
    if mode not in ('check', 'apply', 'rollback'):
        raise ValueError(mode)
    pods = json.loads(cluster.ssh('kubectl -n cpaas-system get pods -l app.cpaas.io/name=frontend -o json'))
    script = Path(__file__).read_text()
    results = {}
    for pod in pods['items']:
        meta = pod['metadata']
        if meta.get('deletionTimestamp'):
            continue
        uid = str(uuid.UUID(meta['uid']))
        host = pod['status'].get('hostIP')
        if host not in [cluster.master, *cluster.workers]:
            raise RuntimeError('Unknown frontend node')
        results[meta['name']] = cluster.ssh('python3 - --node '+uid+' '+mode, script, host)
    return results


if __name__ == '__main__':
    if sys.argv[1:2] == ['--node']:
        print(on_node(*sys.argv[2:]))
    else:
        import re
        from demo import Cluster, CLI
        run, mode = sys.argv[1:]
        if not re.fullmatch('[a-z0-9-]+', run):
            raise ValueError('Invalid job')
        print(reconcile(Cluster(run, CLI/'submissions'/run, False), mode))
