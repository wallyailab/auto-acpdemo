from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import minio_disk as disk
import global_orchestrator as flow


class DiskTests(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.target=Path(tmp.name).resolve()/'minio'
        self.tab=Path(tmp.name).resolve()/'fstab'
        self.tab.write_text('')
        self.uuid='01234567-1234-1234-1234-0123456789ab'
        self.mounted=False
        self.signature=''
        self.calls=[]
        for ctx in [patch.object(disk,'FSTAB',self.tab),patch.object(disk,'TARGET',self.target),
                    patch.object(disk,'run',self.command),patch.object(disk.shutil,'which',return_value=True),
                    patch.object(Path,'iterdir',self.contents)]:
            ctx.start()
            self.addCleanup(ctx.stop)

    def contents(self):
        return iter([])

    def command(self,*args):
        self.calls.append(args[0])
        if args[0]=='findmnt':
            if 'OPTIONS' in args:return 'rw,relatime'
            if '-M' in args:return '8:16 xfs' if self.mounted else ''
            return '8:16 '+str(self.target)+' xfs' if self.mounted else '8:0 / xfs'
        if args[0]=='lsblk':
            return {'SIZE':str(disk.SIZE),'TYPE':'disk','MAJ:MIN':'8:16','MOUNTPOINTS':''}[args[2]]
        if args[0]=='blockdev':return '0'
        if args[0]=='wipefs':return self.signature
        if args[0]=='mkfs.xfs':self.signature='xfs'
        if args[0]=='mount':self.mounted=True
        if args[0]=='blkid':
            if '-t' in args:return disk.DEVICE
            return self.uuid if 'UUID' in args else self.signature
        return ''

    def test_prepare_reuse_and_reboot(self):
        disk.prepare()
        disk.prepare()
        disk.prepare(True)
        self.mounted=False
        disk.prepare()
        self.assertEqual(self.calls.count('mkfs.xfs'),1)
        self.assertEqual(self.calls.count('mount'),2)
        self.assertNotIn('cmp', self.calls)
        self.assertNotIn('df', self.calls)
        self.assertLess(self.calls.index('wipefs'),self.calls.index('mkfs.xfs'))
        self.assertEqual(self.tab.read_text().count('UUID='),1)

    def test_verify_missing(self):
        with self.assertRaises(RuntimeError):disk.prepare(True)
        self.assertNotIn('mkfs.xfs',self.calls)

    def test_signature(self):
        self.signature='LVM2_member'
        with self.assertRaises(RuntimeError):disk.prepare()
        self.assertNotIn('mkfs.xfs',self.calls)

    def test_signature_read_failure(self):
        def fail(*args):
            if args[0]=='wipefs':raise disk.subprocess.CalledProcessError(1,args)
            return self.command(*args)
        with patch.object(disk,'run',fail), self.assertRaises(disk.subprocess.CalledProcessError):
            disk.prepare()
        self.assertNotIn('mkfs.xfs',self.calls)

    def test_conflict(self):
        self.tab.write_text('/dev/vdc '+str(self.target)+' ext4 defaults 0 2\n')
        with self.assertRaises(RuntimeError):disk.prepare()
        self.assertNotIn('mkfs.xfs',self.calls)

    def test_existing_data(self):
        self.target.mkdir()
        with patch.object(Path,'iterdir',lambda p:iter(['volume1'] if p==self.target else [])), self.assertRaises(RuntimeError):
            disk.prepare()
        self.assertNotIn('mkfs.xfs',self.calls)

    def test_foreign_device(self):
        for key,bad in [('TYPE','disk\npart')]:
            with patch.object(disk,'run',lambda *a:bad if key in a else self.command(*a)), self.assertRaises(RuntimeError):
                disk.prepare()
        self.assertNotIn('mkfs.xfs',self.calls)

    def test_stage_scope(self):
        values={'installerHost':{'demoMinioMasterID':'master','ip':'node'},
                'global':{'nodes':{'controlPlanes':[{'ip':'node'}]},'version':{'acpVersion':'4.4.2'}}}
        nodes=[dict(instanceID='master',ip='node',role='control-plane')]
        args=SimpleNamespace(yes=True,dry_run=True)
        with patch.object(flow,'run_child') as child:
            flow.prepare_demo_disk(values,nodes,{},None,args)
            args.dry_run=False
            flow.prepare_demo_disk({},[],{},None,args)
            with self.assertRaises(ValueError):flow.prepare_demo_disk(values,[],{},None,args)
            child.assert_not_called()
            flow.prepare_demo_disk(values,nodes,{},None,args,verify=True)
            self.assertTrue(child.call_args.args[0][-1].endswith(' --verify'))

    def test_standard_demo_artifact_flag(self):
        for version in ("4.4.1","4.4.2"):
            values={"global":{"version":{"acpVersion":version}},"installerHost":{"ip":"192.0.2.1"}}
            self.assertNotIn("--skip-check-artifacts",flow.installer_setup_command(values)[-1])
            values["installerHost"]["demoMinioMasterID"]="instance"
            self.assertTrue(flow.installer_setup_command(values)[-1].endswith("setup.sh --skip-check-artifacts"))
