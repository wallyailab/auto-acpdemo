#!/usr/bin/env python3
import sys
import unittest
from pathlib import Path

ACP_DEPLOY_DIR = Path(__file__).resolve().parent.parent
if str(ACP_DEPLOY_DIR) not in sys.path:
    sys.path.insert(0, str(ACP_DEPLOY_DIR))

from acp_deploy_common.ac_cli import ac_install_remote_script


class AcInstallScriptTests(unittest.TestCase):
    def test_existing_ac_is_moved_before_download(self):
        script = ac_install_remote_script(
            "https://example.invalid/ac-linux-amd64",
            "/usr/bin/ac",
        )

        self.assertIn('existing_ac=$(which ac 2>/dev/null || true)', script)
        self.assertIn('mv -f -- "$existing_ac" "$backup_ac"', script)
        self.assertIn('/tmp/ac-cli-existing-$(date +%s)-$$', script)
        self.assertIn('wget -O "$tmp"', script)
        self.assertIn('mv -f "$tmp" /usr/bin/ac', script)
        self.assertNotIn('rm -f -- "$existing_ac"', script)

    def test_download_always_replaces_target_even_without_force(self):
        script = ac_install_remote_script(
            "https://example.invalid/ac-linux-amd64",
            "/opt/ac-cli/ac",
            force=False,
        )

        self.assertNotIn("[ 0 = '1' ]", script)
        self.assertIn("mv -f \"$tmp\" /opt/ac-cli/ac", script)
        self.assertIn("chmod +x /opt/ac-cli/ac", script)


if __name__ == "__main__":
    unittest.main()
