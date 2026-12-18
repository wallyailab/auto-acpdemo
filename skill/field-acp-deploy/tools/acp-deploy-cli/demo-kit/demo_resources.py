"""Fetch versioned Demo inputs without executing code from a checkout."""
from pathlib import Path
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile

KIT = Path(__file__).resolve().parent
ROOT = KIT.parents[4]
REPO = 'https://github.com/wallyailab/auto-acpdemo.git'
BRANCH = '4.4.2'
LOCK = KIT / 'resources-4.4.2.json'
CACHE = ROOT / 'work/demo-cache'


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def targets(profile="all"):
    from image_prep import WEB
    result = {}
    for name, sha in json.loads((KIT / 'sha256.json').read_text()).items():
        if not re.fullmatch(r'[a-zA-Z0-9_.-]+', name) or name.startswith('.'):
            raise ValueError(name)
        result[name] = (CACHE / name, sha)
    for image, sha in json.loads((KIT / 'offline-lock.json').read_text()).items():
        name = WEB[image][7:] + '.tar'
        result[name] = (KIT / 'offline' / name, sha)
    if profile=="web":
        return {n:v for n,v in result.items() if v[0].parent==KIT/"offline"}
    if profile=="delivery":
        return {n:v for n,v in result.items() if v[0].parent==CACHE}
    if profile!="all":
        raise ValueError(profile)
    return result


def valid(path, sha):
    return not path.is_symlink() and path.is_file() and digest(path) == sha


def filename(name):
    from image_prep import WEB
    names = {digest[7:]+'.tar':ref.split('/')[-1].replace(':','-')+'.tar' for ref,digest in WEB.items()}
    return names.get(name,name)


def restore(source, missing, manifest_sha):
    manifest = source / 'manifest.json'
    if not valid(manifest, manifest_sha):
        raise ValueError('Demo 资源清单校验失败')
    data = json.loads(manifest.read_text())
    if data['version'] != BRANCH:
        raise ValueError('Demo 资源版本不匹配')
    for name, (path, sha) in missing.items():
        entry = data['files'][name]
        if entry['sha256'] != sha:
            raise ValueError('资源摘要不符 ' + name)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.parent.resolve() != path.parent or path.is_symlink():
            raise ValueError('拒绝通过符号链接写入 ' + name)
        with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
            part = Path(tmp) / name
            src = source / entry['path']
            if src.resolve()!=src or source not in src.parents or src.name!=filename(name) or not src.is_file():
                raise ValueError("无效资源路径 "+name)
            shutil.copyfile(src,part)
            if not valid(part, sha):
                raise ValueError('Demo 文件校验失败 ' + name)
            part.chmod(0o700 if name in ('crane', 'crane-linux') else 0o600)
            part.replace(path)


def ensure(check=False, profile="all"):
    files = targets(profile)
    if check:
        missing = [name for name, pair in files.items() if not valid(*pair)]
        if missing:
            raise RuntimeError('缺失或损坏 ' + ', '.join(missing))
        print('仅本地诊断，未下载', len(files), '个文件', flush=True)
        return
    lock = json.loads(LOCK.read_text())
    if lock['branch'] != BRANCH or lock['repo'] != REPO:
        raise ValueError("资源分支与锁文件不符")
    commit = lock['commit']
    if not re.fullmatch('[0-9a-f]{40}', commit):
        raise ValueError('Git 版本号无效')
    # Never let a warm destination or an offline checkout bypass the fetch.
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp).resolve()
        print('GitHub 下载开始', REPO, BRANCH, commit, profile, flush=True)
        def git(*args):
            subprocess.run(['git', *args], check=True, cwd=source,
                           env=dict(os.environ, GIT_TERMINAL_PROMPT='0'), timeout=1800)
        git('init','-q')
        git('remote','add','origin',REPO)
        git('config','remote.origin.promisor','true')
        git('config','remote.origin.partialclonefilter','blob:none')
        git('fetch','-q','--depth=1','--no-tags','--filter=blob:none','origin',commit)
        paths = ['assets/'+('images/' if name.endswith('.tar') else 'tools/')+filename(name)
                 for name in files]
        git('checkout','-q',commit,'--','manifest.json',*paths)
        restore(source, files, lock['manifestSha256'])
    print('GitHub 下载并通过 SHA256 校验', commit, len(files), '个文件', *paths, flush=True)


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check',action='store_true')
    parser.add_argument('--profile',choices=['all','web','delivery'],default='all')
    args=parser.parse_args()
    ensure(args.check,args.profile)
