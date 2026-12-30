import os
from pathlib import Path
import subprocess as sp
import tempfile
import unittest
from unittest.mock import patch
import image_prep as ip


class ImageTests(unittest.TestCase):
    def test_recheck_after_lost_import_response(self):
        with patch.object(ip, "payload", return_value=b"test"), patch.object(ip.time, "sleep"), \
             patch.object(ip, "remote", side_effect=[sp.CalledProcessError(41, "probe"),
                          sp.TimeoutExpired("import", 420), b"ok"]) as remote:
            ip.prepare(["node"], {"target": "digest"})
            self.assertEqual([len(c.args) for c in remote.call_args_list], [2, 3, 2])
            self.assertEqual(remote.call_args_list[0], remote.call_args_list[2])

    def test_retry_is_bounded(self):
        with patch.object(ip, "payload", return_value=b"test"), patch.object(ip.time, "sleep"), \
             patch.object(ip, "remote", side_effect=sp.CalledProcessError(255, "probe")) as remote:
            with self.assertRaisesRegex(RuntimeError, "SSH 重试失败"):
                ip.prepare(["node"], {"target": "digest"})
            self.assertEqual(remote.call_count, 2)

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
                provision()  # successful import is not followed by another probe
                with self.assertRaisesRegex(RuntimeError, "冲突"):
                    provision()
