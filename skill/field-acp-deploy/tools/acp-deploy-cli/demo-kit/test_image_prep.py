import os
from pathlib import Path
import subprocess as sp
import tempfile
import unittest
from unittest.mock import patch
import image_prep as ip


class ImageTests(unittest.TestCase):
    def test_bundle(self):
        with patch.object(ip.sp, "run", side_effect=AssertionError):
            ip.preflight()
        with tempfile.TemporaryDirectory() as folder, patch.object(ip, "BUNDLE", Path(folder)):
            with self.assertRaisesRegex(RuntimeError, "缺失"):
                ip.preflight()
            digest = next(iter(ip.WEB.values()))
            (Path(folder) / (digest[7:] + ".tar")).write_bytes(b"broken")
            with self.assertRaisesRegex(RuntimeError, "校验失败"):
                ip.preflight()

    def test_local_only(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for command, body in {
                "ctr": '''case "$4" in
ls) if [ "$5" = -q ]; then cut -d' ' -f1 state; else cat state; fi ;;
import) echo "$TARGET type $DIGEST" >> state; echo import >> log ;;
*) exit 9 ;;
esac''',
                "crictl": 'test "$1" = inspecti && grep -F "$2 " state',
            }.items():
                path = root / command
                path.write_text("#!/bin/sh\n" + body)
                path.chmod(0o700)
            target, digest = next(iter(ip.WEB.items()))
            env = dict(os.environ, PATH=folder+":"+os.environ["PATH"], DIGEST=digest, TARGET=target)
            def run(node, cmd, data=None):
                self.assertNotIn("pull", cmd)
                return sp.check_output(["bash", "-c", cmd], input=data, cwd=folder, env=env)
            state = root / "state"
            state.touch()
            with patch.object(ip, "remote", run):
                def provision():
                    ip.prepare(["node"], {target: digest})
                provision()
                provision()
                self.assertEqual((root / "log").read_text().splitlines(), ["import"])
                state.write_text(target + " type wrong\n")
                with self.assertRaisesRegex(RuntimeError, "冲突"):
                    provision()
                state.write_text("")
                env["DIGEST"] = "wrong"
                with self.assertRaisesRegex(RuntimeError, "验收失败"):
                    provision()
