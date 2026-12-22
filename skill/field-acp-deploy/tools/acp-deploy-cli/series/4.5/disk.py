"""Executed only on the dedicated ACP 4.5 laboratory registry, before installer setup."""
import fcntl
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

DEVICE = '/dev/vdb'
SIZE = 50 * 1024**3
TARGET = Path('/cpaas/registry')
FSTAB = Path('/etc/fstab')


def run(*args):
    return subprocess.check_output(args, text=True).strip()


def require(ok, reason):
    if not ok:
        raise RuntimeError('Registry 数据盘检查失败，停止安装：' + reason)


def topology():
    require(run('lsblk', '-dnbo', 'SIZE', DEVICE) == str(SIZE), '容量不是 50 GiB')
    require(run('lsblk', '-nro', 'TYPE', DEVICE) == 'disk', '不是独立裸盘或存在分区')
    require(run('blockdev', '--getro', DEVICE) == '0', '设备只读')
    require(not any(Path('/sys/block/vdb/holders').iterdir()), '设备被 LVM/RAID 等占用')
    require(TARGET.resolve() == TARGET and not TARGET.is_symlink(), '挂载路径包含软链接')
    return run('lsblk', '-dno', 'MAJ:MIN', DEVICE)


def prepare(verify_only=False):
    for tool in ('lsblk','blockdev','blkid','findmnt','wipefs','cmp','mkfs.xfs','mount','systemctl'):
        require(shutil.which(tool), '缺少 '+tool)
    number = topology()
    entries = [line.split() for line in FSTAB.read_text().splitlines()
               if line.strip() and not line.lstrip().startswith('#')]
    mounts = [line.split() for line in run('findmnt','-rn','-o','MAJ:MIN,TARGET,FSTYPE').splitlines()]
    target = str(TARGET)
    active = [m for m in mounts if m[0] == number or m[1] == target or m[1].startswith(target+'/')]
    configured = [row for row in entries if len(row)>1 and
                  (row[0]==DEVICE or row[1]==target or row[1].startswith(target+'/'))]
    if active:
        require(active == [[number,target,'xfs']], '挂载点、设备或文件系统冲突')
    else:
        require(not verify_only, '已登记的数据盘没有挂载')
        require(not TARGET.exists() or (TARGET.is_dir() and not any(TARGET.iterdir())),
                '目标目录已有数据，需要独立迁移')
        require(not Path('/etc/systemd/system/mirror-registry.service').exists(), '已存在 Registry 实例')
        if not configured:
            require(not run('wipefs','--noheadings','--output','TYPE',DEVICE), '发现已有签名')
            print('开始逐字节核对 50 GiB 仓库节点数据盘', flush=True)
            run('cmp','-n',str(SIZE),DEVICE,'/dev/zero')
            require(topology()==number and not run('lsblk','-nro','MOUNTPOINTS',DEVICE),
                    '检查期间设备发生变化')
            require(not run('wipefs','--noheadings','--output','TYPE',DEVICE), '发现新签名')
            run('mkfs.xfs',DEVICE)  # Never force an overwrite.
    uuid = run('blkid','-s','UUID','-o','value',DEVICE)
    require(re.fullmatch(r'[0-9a-fA-F-]{36}',uuid) and
            run('blkid','-s','TYPE','-o','value',DEVICE)=='xfs', 'UUID 或 XFS 校验失败')
    source = 'UUID='+uuid
    require(run('blkid','-c','/dev/null','-t',source,'-o','device') == DEVICE, 'UUID 不唯一')
    row = [source,target,'xfs','defaults','0','0']
    if configured or active:
        require(configured == [row] and [r for r in entries if r[0]==source]==[row],
                'fstab 必须唯一对应数据盘 UUID 和 Registry 路径')
    else:
        require(not any(r[0]==source for r in entries), 'UUID 已有其他配置')
        with FSTAB.open('a') as f:
            f.write('\n'+' '.join(row)+'\n')
            f.flush()
            os.fsync(f.fileno())
    if not active:
        TARGET.mkdir(parents=True,exist_ok=True)
        run('systemctl','daemon-reload')
        run('mount',target)
    require(run('findmnt','-rn','-M',target,'-o','MAJ:MIN,FSTYPE') == number+' xfs',
            '实际挂载设备不符')
    require('rw' in run('findmnt','-rn','-M',target,'-o','OPTIONS').split(','), '挂载点不可写')
    print('Registry 数据盘就绪',DEVICE,target,run('df','-h',target))


if __name__ == '__main__':
    if '--verify' in sys.argv:
        prepare(True)
        sys.exit(0)
    with open('/run/acp-demo-registry.lock','a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        prepare()
