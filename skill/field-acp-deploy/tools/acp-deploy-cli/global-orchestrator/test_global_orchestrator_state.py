#!/usr/bin/env python3
import importlib.util
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

ACP_DEPLOY_DIR = Path(__file__).resolve().parent.parent
if str(ACP_DEPLOY_DIR) not in sys.path:
    sys.path.insert(0, str(ACP_DEPLOY_DIR))

from acp_deploy_common.process import CommandResult


MODULE_PATH = Path(__file__).with_name("global_orchestrator.py")
SPEC = importlib.util.spec_from_file_location("global_orchestrator_state_under_test", MODULE_PATH)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def command_result(returncode: int) -> CommandResult:
    return CommandResult(
        args=["ssh"],
        returncode=returncode,
        stdout="",
        stderr="",
        started_at="2026-11-10T00:00:00Z",
        finished_at="2026-11-10T00:00:01Z",
        duration_seconds=1,
    )


class OrchestratorStateTests(unittest.TestCase):
    def setUp(self):
        # Notification tests mock the send functions and explicitly opt in.
        enabled = patch.object(MODULE, "external_webhook_notifications_enabled", return_value=True)
        enabled.start()
        self.addCleanup(enabled.stop)

    @patch.object(MODULE, "check_productbase_artifacts", return_value={"missing": ["example-plugin"], "unknown": []})
    @patch.object(MODULE, "run_child")
    def test_selected_package_upload_does_not_require_ac_or_long_lived_token(self, run_child, artifacts):
        with tempfile.TemporaryDirectory() as directory:
            state_file = Path(directory) / "state.json"
            output = Path(directory) / "extensions.yaml"
            values = {
                "installerHost": {"ip": "10.0.0.10"},
                "acCli": {"enabled": False, "token": {"outputFile": str(Path(directory) / "absent.env")}},
                "global": {"admin": {"username": "admin", "password": "existing-test-password"}},
                "globalExtensions": {"enabled": True, "plugins": [{"name": "example-plugin", "packagePath": "/root/example.tgz"}]},
            }
            MODULE.run_install_global_extensions(values, {"stages": {}}, state_file, output, Namespace(yes=True, dry_run=False))
            config = MODULE.load_yaml(output)
            self.assertEqual(config["platform"]["tokenEnv"], "")
            self.assertEqual(run_child.call_args.kwargs["env"]["ACP_EXTENSION_PASSWORD"], "existing-test-password")
            self.assertNotIn("password", config["platform"])

    def test_main_plan_only_calls_prepare(self):
        args = Namespace(dry_run=False,yes=False,values="values.yaml",step="plan-only",
                         resume=False,from_stage=None,retry_install_global=False)
        with patch.object(MODULE,"parse_args",return_value=args), patch.object(
                MODULE,"resolve_values_path",return_value=Path(args.values)), patch.object(
                MODULE,"prepare",return_value=({}, {}, None, None, None, None, [])) as prepare_call, patch.object(
                MODULE,"print_plan"):
            self.assertEqual(MODULE.main(),0)
            prepare_call.assert_called_once_with(Path(args.values),args)

    def test_parallel_prepare_joins_and_keeps_both_stages(self):
        import threading
        gate=threading.Barrier(2,timeout=3)
        def disk(values,nodes,state,path,args):
            gate.wait()
            state["stages"]["prepareMinioDisk"]={"status":"success"}
        def bootstrap(values,state,path,args):
            gate.wait()
            state["stages"]["bootstrapPackages"]={"status":"success"}
        with tempfile.TemporaryDirectory() as tmp, patch.object(MODULE,"prepare_demo_disk",disk), patch.object(
                MODULE,"run_bootstrap_packages",bootstrap):
            state={"valuesFile":"test","stages":{}}
            MODULE.parallel_demo_prepare({},[],state,Path(tmp)/"state.json",None)
            self.assertEqual(set(state["stages"]),{"prepareMinioDisk","bootstrapPackages"})

    def test_parallel_prepare_fails_closed(self):
        for failed in ("prepare_demo_disk","run_bootstrap_packages"):
            with tempfile.TemporaryDirectory() as tmp, patch.object(MODULE,"prepare_demo_disk"), patch.object(
                    MODULE,"run_bootstrap_packages"):
                getattr(MODULE,failed).side_effect=RuntimeError("blocked")
                with self.assertRaisesRegex(RuntimeError,"blocked"):
                    MODULE.parallel_demo_prepare({},[],{"valuesFile":"test"},Path(tmp)/"state.json",None)

    def test_node_init_targets_deduplicates_same_ip_across_roles(self):
        values = {
            "ssh": {"username": "root", "port": 22, "keyFile": "~/.ssh/id_rsa"},
            "global": {
                "nodes": {
                    "controlPlanes": [
                        {"ip": "10.0.0.10", "displayName": "global-control-plane-1"}
                    ],
                    "workers": [
                        {"ip": "10.0.0.10", "displayName": "global-worker-1"},
                        {"ip": "10.0.0.11", "displayName": "global-worker-2"},
                    ],
                }
            },
        }

        targets = MODULE.node_init_targets(values)

        self.assertEqual([target["ip"] for target in targets], ["10.0.0.10", "10.0.0.11"])
        self.assertEqual(targets[0]["displayName"], "global-control-plane-1")

    def test_resume_stage_from_state_skips_completed_stages(self):
        state = {
            "stages": {
                "downloadInstaller": {"status": "success"},
                "installAcCli": {"status": "success"},
                "initNodes": {"status": "success"},
                "bootstrapPackages": {"status": "success"},
                "setupInstaller": {"status": "success"},
                "installGlobal": {"status": "success"},
            }
        }

        self.assertEqual(
            MODULE.resume_stage_from_state(state, retry_install_global=False),
            "acLogin",
        )

    def test_resume_stage_requires_explicit_install_global_retry_gate(self):
        state = {
            "stages": {
                "downloadInstaller": {"status": "success"},
                "installAcCli": {"status": "success"},
                "initNodes": {"status": "success"},
                "bootstrapPackages": {"status": "success"},
                "setupInstaller": {"status": "success"},
                "installGlobal": {"status": "failed"},
            }
        }

        with self.assertRaisesRegex(ValueError, "Job Manager 确认"):
            MODULE.resume_stage_from_state(state, retry_install_global=False)
        self.assertEqual(
            MODULE.resume_stage_from_state(state, retry_install_global=True),
            "installGlobal",
        )

    def test_resume_stage_returns_none_when_everything_is_complete(self):
        state = {"stages": {stage: {"status": "success"} for stage in MODULE.RESUME_STAGE_ORDER}}
        self.assertIsNone(MODULE.resume_stage_from_state(state, retry_install_global=False))

    def test_update_stage_repairs_redacted_stage_and_clears_stale_error(self):
        state = {
            "status": "failed",
            "lastError": {"stage": "generatePlatformToken"},
            "stages": {"generatePlatformToken": "***REDACTED***"},
        }

        MODULE.update_stage(
            state,
            "generatePlatformToken",
            {"status": "success", "finishedAt": "now"},
        )

        self.assertEqual(state["status"], "success")
        self.assertNotIn("lastError", state)
        self.assertEqual(state["stages"]["generatePlatformToken"]["status"], "success")

    @patch.object(MODULE.time, "sleep")
    @patch.object(MODULE.time, "monotonic", side_effect=[0, 1, 2])
    @patch.object(MODULE, "run_recorded_command")
    def test_wait_for_ssh_recovery_retries_until_ready(
        self,
        run_command,
        _monotonic,
        _sleep,
    ):
        run_command.side_effect = [command_result(255), command_result(0)]
        values = {
            "execution": {
                "nodeInitSshRecoveryTimeoutSeconds": 30,
                "nodeInitSshRecoveryPollIntervalSeconds": 1,
            },
            "ssh": {"connectTimeout": 1},
        }
        target = {
            "ip": "10.0.0.10",
            "username": "root",
            "port": 22,
            "keyFile": "~/.ssh/id_rsa",
        }

        recovered = MODULE.wait_for_ssh_recovery(values, [target])

        self.assertEqual([item["ip"] for item in recovered], ["10.0.0.10"])
        self.assertEqual(run_command.call_count, 2)
        _sleep.assert_called_once_with(1)

    def test_build_platform_install_values_injects_legacy_ait_repositories_for_acp_40(self):
        values = {
            "global": {
                "version": {
                    "acpVersion": "4.0.12",
                    "platformVersion": "v4.0.12",
                },
                "nodes": {
                    "controlPlanes": [{"ip": "10.0.0.10"}],
                    "workers": [],
                },
                "console": {"platformDomain": "10.0.0.10"},
                "network": {},
                "admin": {"username": "admin", "password": "test"},
                "registry": {},
            },
            "installerHost": {"ip": "10.0.0.10"},
            "ssh": {"username": "root", "port": 22, "keyFile": "~/.ssh/id_rsa"},
        }

        generated = MODULE.build_platform_install_values(values)

        self.assertEqual(generated["version"]["kubernetesRepository"], "ait/kube-node")
        self.assertEqual(generated["version"]["criRepository"], "ait/cri-containerd")
        self.assertEqual(generated["version"]["versionRepositoryPolicy"], "legacy-ait")
        self.assertEqual(generated["installerConfig"]["product"], ["base", "acp"])
        self.assertEqual(
            generated["installerConfig"]["elasticSearch"],
            {"runOnMaster": False, "isUseDefault": False},
        )

    def test_all_acp_profiles_disable_builtin_elasticsearch_by_default(self):
        for acp_version in ("4.0.12", "4.1.9", "4.2.6", "4.3.1", "4.4.1", "4.5.0"):
            with self.subTest(acp_version=acp_version):
                values = {
                    "global": {
                        "version": {"acpVersion": acp_version},
                        "nodes": {
                            "controlPlanes": [{"ip": "10.0.0.10"}],
                            "workers": [],
                        },
                        "console": {"platformDomain": "10.0.0.10"},
                        "network": {},
                        "admin": {"username": "admin", "password": "test"},
                        "registry": {},
                    },
                    "installerHost": {"ip": "10.0.0.10"},
                    "ssh": {
                        "username": "root",
                        "port": 22,
                        "keyFile": "~/.ssh/id_rsa",
                    },
                }

                generated = MODULE.build_platform_install_values(values)

                self.assertEqual(
                    generated["installerConfig"]["elasticSearch"],
                    {"runOnMaster": False, "isUseDefault": False},
                )
                if acp_version.startswith(("4.0.", "4.1.", "4.2.")):
                    self.assertEqual(
                        generated["installerConfig"]["product"], ["base", "acp"]
                    )

    def test_missing_profile_elasticsearch_config_still_uses_disabled_default(self):
        values = {
            "global": {
                "version": {"acpVersion": "4.1.9"},
                "nodes": {"controlPlanes": [{"ip": "10.0.0.10"}], "workers": []},
                "console": {"platformDomain": "10.0.0.10"},
                "network": {},
                "admin": {"username": "admin", "password": "test"},
                "registry": {},
            },
            "installerHost": {"ip": "10.0.0.10"},
            "ssh": {"username": "root", "port": 22, "keyFile": "~/.ssh/id_rsa"},
        }
        profile_without_elasticsearch = {
            "installer": {"globalConfig": {"product": ["base", "acp"]}},
            "kubernetes": {"global": {}},
            "profile": {},
        }

        with patch.object(MODULE, "resolve_acp_profile", return_value=profile_without_elasticsearch):
            generated = MODULE.build_platform_install_values(values)

        self.assertEqual(
            generated["installerConfig"]["elasticSearch"],
            {"runOnMaster": False, "isUseDefault": False},
        )

    def test_explicit_installer_config_overrides_acp_profile(self):
        values = {
            "global": {
                "version": {"acpVersion": "4.0.12"},
                "installerConfig": {"elasticSearch": {"runOnMaster": True}},
                "nodes": {"controlPlanes": [{"ip": "10.0.0.10"}], "workers": []},
                "console": {"platformDomain": "10.0.0.10"},
                "network": {},
                "admin": {"username": "admin", "password": "test"},
                "registry": {},
            },
            "installerHost": {"ip": "10.0.0.10"},
            "ssh": {"username": "root", "port": 22, "keyFile": "~/.ssh/id_rsa"},
        }

        generated = MODULE.build_platform_install_values(values)

        self.assertEqual(
            generated["installerConfig"]["elasticSearch"],
            {"runOnMaster": True, "isUseDefault": False},
        )

    def test_legacy_elasticsearch_disable_config_is_removed_from_extra_plugins(self):
        values = {
            "global": {
                "version": {"acpVersion": "4.0.12"},
                "nodes": {"controlPlanes": [{"ip": "10.0.0.10"}], "workers": []},
                "console": {"platformDomain": "10.0.0.10"},
                "network": {},
                "admin": {"username": "admin", "password": "test"},
                "registry": {},
                "extraPlugins": {
                    "elasticSearch": {"runOnMaster": False, "isUseDefault": False},
                    "supportedPlugin": {"enabled": True},
                },
            },
            "installerHost": {"ip": "10.0.0.10"},
            "ssh": {"username": "root", "port": 22, "keyFile": "~/.ssh/id_rsa"},
        }

        generated = MODULE.build_platform_install_values(values)

        self.assertEqual(
            generated["installerConfig"]["elasticSearch"],
            {"runOnMaster": False, "isUseDefault": False},
        )
        self.assertNotIn("elasticSearch", generated["extraPlugins"])
        self.assertEqual(
            generated["extraPlugins"]["supportedPlugin"],
            {"enabled": True},
        )

    def test_non_disable_elasticsearch_extra_plugin_is_rejected(self):
        values = {
            "global": {
                "version": {"acpVersion": "4.0.12"},
                "nodes": {"controlPlanes": [{"ip": "10.0.0.10"}], "workers": []},
                "console": {"platformDomain": "10.0.0.10"},
                "network": {},
                "admin": {"username": "admin", "password": "test"},
                "registry": {},
                "extraPlugins": {
                    "elasticSearch": {"runOnMaster": True, "isUseDefault": False}
                },
            },
            "installerHost": {"ip": "10.0.0.10"},
            "ssh": {"username": "root", "port": 22, "keyFile": "~/.ssh/id_rsa"},
        }

        with self.assertRaisesRegex(ValueError, "global.extraPlugins.elasticSearch 不受支持"):
            MODULE.build_platform_install_values(values)

    def test_explicit_version_repositories_override_acp_profile(self):
        values = {
            "global": {
                "version": {
                    "acpVersion": "4.0.12",
                    "kubernetesRepository": "custom/kube-node",
                    "criRepository": "custom/cri-containerd",
                },
                "nodes": {"controlPlanes": [{"ip": "10.0.0.10"}], "workers": []},
                "console": {"platformDomain": "10.0.0.10"},
                "network": {},
                "admin": {"username": "admin", "password": "test"},
                "registry": {},
            },
            "installerHost": {"ip": "10.0.0.10"},
            "ssh": {"username": "root", "port": 22, "keyFile": "~/.ssh/id_rsa"},
        }

        generated = MODULE.build_platform_install_values(values)

        self.assertEqual(generated["version"]["kubernetesRepository"], "custom/kube-node")
        self.assertEqual(generated["version"]["criRepository"], "custom/cri-containerd")

    def test_build_global_extensions_values_keeps_required_order(self):
        values = {
            "run": {"name": "quick-global-441-test"},
            "installerHost": {"ip": "10.0.0.10"},
            "ssh": {"username": "root", "port": 22, "keyFile": "~/.ssh/id_rsa"},
            "global": {
                "console": {"platformDomain": "10.0.0.10", "httpsPort": 443},
                "version": {"platformVersion": "v4.4.1"},
            },
            "acCli": {
                "enabled": True,
                "token": {
                    "outputEnvName": "ACP_PLATFORM_TOKEN",
                    "outputFile": "/tmp/platform-token.env",
                },
            },
            "globalExtensions": {
                "enabled": True,
                "plugins": [
                    {"name": "console", "package": {"appID": "console"}},
                    {"name": "console-central", "package": {"appID": "console-central"}},
                    {"name": "container-platform", "package": {"appID": "container-platform"}},
                    {"name": "console-marketplace", "package": {"appID": "console-marketplace"}},
                    {"name": "i18n-zh", "package": {"appID": "i18n-zh"}},
                    {"name": "gatewayapi-plugin", "package": {"appID": "gatewayapi-plugin"}},
                    {"name": "web-cli", "package": {"appID": "web-cli"}},
                ],
            },
        }

        generated = MODULE.build_global_extensions_values(values, Path("/tmp/run-state.json"))

        self.assertEqual(
            [item["name"] for item in generated["extensions"]["plugins"]],
            [
                "console",
                "console-central",
                "container-platform",
                "console-marketplace",
                "i18n-zh",
                "gatewayapi-plugin",
                "web-cli",
            ],
        )
        self.assertEqual(generated["violet"]["ac"]["platformVersion"], "v4.4.1")
        self.assertEqual(generated["platform"]["tokenEnv"], "ACP_PLATFORM_TOKEN")
        self.assertEqual(generated["extensions"]["plugins"][-3:], [
            {"name": "i18n-zh", "version": "", "packagePath": "", "package": {"appID": "i18n-zh", "enabled": True}, "targetCluster": "global", "moduleInfoName": "global-i18n-zh", "config": {}, "valuesOverride": {}, "push": {"enabled": True}, "wait": {"enabled": True}},
            {"name": "gatewayapi-plugin", "version": "", "packagePath": "", "package": {"appID": "gatewayapi-plugin", "enabled": True}, "targetCluster": "global", "moduleInfoName": "global-gatewayapi-plugin", "config": {}, "valuesOverride": {}, "push": {"enabled": True}, "wait": {"enabled": True}},
            {"name": "web-cli", "version": "", "packagePath": "", "package": {"appID": "web-cli", "enabled": True}, "targetCluster": "global", "moduleInfoName": "global-web-cli", "config": {}, "valuesOverride": {}, "push": {"enabled": True}, "wait": {"enabled": True}},
        ])
        self.assertNotIn("unique-platform-token-marker", str(generated))
        self.assertNotIn("tokenFile", generated["platform"])

    @patch.object(MODULE, "run_child")
    @patch.object(MODULE, "check_productbase_artifacts")
    def test_install_global_extensions_passes_token_only_in_env(
        self,
        artifact_check,
        run_child,
    ):
        artifact_check.return_value = {
            "status": "failed",
            "missing": ["console"],
            "unknown": [],
            "items": [],
        }
        token = "unique-platform-token-marker"
        with tempfile.TemporaryDirectory() as directory:
            token_file = Path(directory) / "platform-token.env"
            token_file.write_text(f"ACP_PLATFORM_TOKEN='{token}'\n", encoding="utf-8")
            token_file.chmod(0o600)
            state_file = Path(directory) / "state.json"
            generated = Path(directory) / "extensions.yaml"
            values = {
                "installerHost": {"ip": "10.0.0.10"},
                "global": {"console": {"platformDomain": "10.0.0.10"}},
                "acCli": {
                    "enabled": True,
                    "token": {
                        "outputEnvName": "ACP_PLATFORM_TOKEN",
                        "outputFile": str(token_file),
                    },
                },
                "globalExtensions": {
                    "enabled": True,
                    "plugins": [{"name": "console", "package": {"appID": "console"}}],
                },
            }
            state = {"stages": {}}

            MODULE.run_install_global_extensions(
                values,
                state,
                state_file,
                generated,
                Namespace(yes=True, dry_run=False),
            )

        argv = run_child.call_args.args[0]
        self.assertNotIn(token, " ".join(argv))
        self.assertEqual(run_child.call_args.kwargs["env"]["ACP_PLATFORM_TOKEN"], token)
        self.assertEqual(run_child.call_args.kwargs["secrets"], [token])

    @patch.object(MODULE, "check_productbase_artifacts")
    @patch.object(MODULE, "run_child")
    @patch.object(MODULE, "read_token_env_file", return_value="token")
    def test_install_global_extensions_retains_ready_plugins_for_install(
        self,
        _read_token,
        run_child,
        artifact_check,
    ):
        artifact_check.return_value = {
            "status": "failed",
            "missing": ["console-marketplace"],
            "unknown": [],
            "items": [],
        }
        with tempfile.TemporaryDirectory() as directory:
            token_file = Path(directory) / "platform-token.env"
            token_file.write_text("ACP_PLATFORM_TOKEN='token'\n", encoding="utf-8")
            token_file.chmod(0o600)
            state_file = Path(directory) / "state.json"
            generated = Path(directory) / "extensions.yaml"
            values = {
                "run": {"name": "run"},
                "installerHost": {"ip": "10.0.0.10"},
                "acCli": {
                    "token": {
                        "outputEnvName": "ACP_PLATFORM_TOKEN",
                        "outputFile": str(token_file),
                    },
                },
                "globalExtensions": {
                    "enabled": True,
                    "plugins": [
                        {"name": "console", "package": {"appID": "console"}},
                        {
                            "name": "console-marketplace",
                            "package": {"appID": "console-marketplace"},
                        },
                    ],
                },
            }
            state = {"stages": {}}

            MODULE.run_install_global_extensions(
                values,
                state,
                state_file,
                generated,
                Namespace(yes=True, dry_run=False),
            )
            generated_values = MODULE.load_yaml(generated)

        self.assertEqual(
            [item["name"] for item in generated_values["extensions"]["plugins"]],
            ["console", "console-marketplace"],
        )
        self.assertEqual(
            state["stages"]["installGlobalExtensions"]["alreadyPresent"],
            ["console"],
        )
        run_child.assert_called_once()

    @patch.object(MODULE, "check_productbase_artifacts")
    @patch.object(MODULE, "run_child")
    def test_install_global_extensions_checks_installation_when_all_ready(
        self,
        run_child,
        artifact_check,
    ):
        artifact_check.return_value = {
            "status": "success",
            "missing": [],
            "unknown": [],
            "items": [{"name": "console", "ready": True}],
        }
        with tempfile.TemporaryDirectory() as directory:
            state_file = Path(directory) / "state.json"
            generated = Path(directory) / "extensions.yaml"
            values = {
                "installerHost": {"ip": "10.0.0.10"},
                "globalExtensions": {
                    "enabled": True,
                    "plugins": [
                        {"name": "console", "package": {"appID": "console"}},
                    ],
                },
            }
            state = {"stages": {}}

            MODULE.run_install_global_extensions(
                values,
                state,
                state_file,
                generated,
                Namespace(yes=True, dry_run=False),
            )

        self.assertEqual(
            state["stages"]["installGlobalExtensions"]["plugins"],
            ["console"],
        )
        run_child.assert_called_once()

    @patch.object(MODULE, "notify_platform_access")
    def test_notify_global_is_idempotent(self, notify):
        notify.return_value = {"status": "success", "channel": "wecom"}
        with tempfile.TemporaryDirectory() as directory:
            state_file = Path(directory) / "run-state.json"
            access_file = Path(directory) / "run-access.txt"
            access_file.write_text("local secret", encoding="utf-8")
            access_file.chmod(0o600)
            values = {
                "run": {"name": "run"},
                "paths": {"platformAccessFile": str(access_file)},
                "global": {
                    "admin": {
                        "username": "admin",
                        "password": "<redacted>",
                    },
                },
                "globalExtensions": {"enabled": False},
            }
            state = {
                "stages": {
                    "installGlobal": {"status": "success"},
                    "verify": {"status": "success"},
                },
            }
            args = Namespace(yes=True, dry_run=False)

            first = MODULE.run_notify_global(values, state, state_file, args)
            second = MODULE.run_notify_global(values, state, state_file, args)

        self.assertEqual(first["status"], "success")
        self.assertEqual(second["eventKey"], first["eventKey"])
        notify.assert_called_once()

    @patch.object(MODULE, "notify_global_status")
    def test_notify_global_attempts_status_notification_when_blocked(self, notify):
        notify.return_value = {"status": "success", "channel": "wecom"}
        with tempfile.TemporaryDirectory() as directory:
            state_file = Path(directory) / "run-state.json"
            access_file = Path(directory) / "run-access.txt"
            access_file.write_text("local secret", encoding="utf-8")
            access_file.chmod(0o600)
            values = {
                "run": {"name": "run"},
                "paths": {"platformAccessFile": str(access_file)},
                "global": {"admin": {"username": "admin", "password": "<redacted>"}},
                "globalExtensions": {"enabled": False},
            }
            state = {"stages": {"installGlobal": {"status": "failed"}, "verify": {"status": "failed"}}}

            result = MODULE.run_notify_global(values, state, state_file, Namespace(yes=True, dry_run=False))

        self.assertEqual(result["status"], "success")
        self.assertIn("install-global-not-success", result["blockers"])
        notify.assert_called_once()

    def test_status_notification_marks_verify_failure_partial(self):
        values = {
            "cluster": {"name": "global"},
            "global": {
                "version": {"acpVersion": "4.4.1"},
                "console": {"platformDomain": "10.0.0.10"},
            },
        }
        state = {
            "stages": {
                "installGlobal": {"status": "success"},
                "installGlobalExtensions": {"status": "success"},
                "verify": {"status": "failed"},
            },
            "lastError": {
                "stage": "verify",
                "message": "web-cli 期望 v4.2.5，实际 v4.2.12",
            },
        }

        content = MODULE.build_global_status_notification_markdown(
            values,
            state,
            ["verify-not-success"],
        )

        self.assertIn("总体状态：`partial`", content)
        self.assertIn("安装器已结束，但部署验收未通过，环境尚未完成", content)
        self.assertIn("web-cli 期望 v4.2.5，实际 v4.2.12", content)
        self.assertIn("\n- 提示阶段", content)
        self.assertNotIn("登录密码", content)

    @patch.object(MODULE, "send_new_global_default_admin_if_configured")
    def test_partial_notification_sends_default_credentials(self, send_default_admin):
        send_default_admin.return_value = {
            "status": "success",
            "channel": "wecom",
        }
        values = {
            "cluster": {"name": "global"},
            "global": {
                "admin": {
                    "username": "admin",
                    "password": "<redacted>",
                },
                "version": {"acpVersion": "4.4.1"},
                "console": {"platformDomain": "10.0.0.10"},
            },
        }
        state = {
            "stages": {
                "installGlobal": {"status": "success"},
                "installGlobalExtensions": {"status": "success"},
                "verify": {"status": "failed"},
            },
            "lastError": {
                "stage": "verify",
                "message": "web-cli 期望 v4.2.5，实际 v4.2.12",
            },
        }

        result = MODULE.notify_global_status(
            values,
            state,
            ["verify-not-success"],
        )

        self.assertEqual(result["status"], "success")
        content = send_default_admin.call_args.args[0]
        self.assertIn("总体状态：`partial`", content)
        self.assertIn("验收提示", content)
        self.assertIn("用户名：`admin`", content)
        self.assertIn(MODULE.ACP_DEFAULT_ADMIN_PASSWORD_LINE, content)

    @patch.object(MODULE, "send_wecom_robot_if_configured")
    @patch.object(MODULE, "send_new_global_default_admin_if_configured")
    def test_failed_notification_does_not_send_credentials(
        self,
        send_default_admin,
        send_status,
    ):
        send_status.return_value = {
            "status": "success",
            "channel": "wecom",
        }
        values = {
            "cluster": {"name": "global"},
            "global": {
                "admin": {
                    "username": "admin",
                    "password": "<redacted>",
                },
                "console": {"platformDomain": "10.0.0.10"},
            },
        }
        state = {
            "stages": {
                "installGlobal": {"status": "failed"},
                "verify": {"status": "failed"},
            }
        }

        MODULE.notify_global_status(
            values,
            state,
            ["install-global-not-success", "verify-not-success"],
        )

        send_default_admin.assert_not_called()
        content = send_status.call_args.args[0]
        self.assertIn("总体状态：`failed`", content)
        self.assertIn("未发送平台登录凭据", content)
        self.assertNotIn(MODULE.ACP_DEFAULT_ADMIN_PASSWORD_LINE, content)

    @patch.object(MODULE, "notify_global_status")
    def test_partial_then_success_uses_distinct_event_keys(self, notify):
        notify.return_value = {"status": "success", "channel": "wecom"}
        with tempfile.TemporaryDirectory() as directory:
            state_file = Path(directory) / "run-state.json"
            access_file = Path(directory) / "run-access.txt"
            access_file.write_text("local secret", encoding="utf-8")
            access_file.chmod(0o600)
            values = {
                "run": {"name": "run"},
                "paths": {"platformAccessFile": str(access_file)},
                "global": {
                    "admin": {
                        "username": "admin",
                        "password": "<redacted>",
                    },
                },
                "globalExtensions": {"enabled": False},
            }
            state = {
                "stages": {
                    "installGlobal": {"status": "success"},
                    "verify": {"status": "failed"},
                },
            }
            args = Namespace(yes=True, dry_run=False)

            partial = MODULE.run_notify_global(values, state, state_file, args)
            state["stages"]["verify"]["status"] = "success"
            success = MODULE.run_notify_global(values, state, state_file, args)

        self.assertTrue(partial["eventKey"].endswith(":partial"))
        self.assertTrue(success["eventKey"].endswith(":success"))
        self.assertEqual(notify.call_count, 2)

    @patch.object(MODULE, "notify_global_status")
    def test_notify_global_blocks_non_default_admin_password(self, notify):
        notify.return_value = {"status": "success", "channel": "wecom"}
        with tempfile.TemporaryDirectory() as directory:
            state_file = Path(directory) / "run-state.json"
            access_file = Path(directory) / "run-access.txt"
            access_file.write_text("local secret", encoding="utf-8")
            access_file.chmod(0o600)
            values = {
                "run": {"name": "run"},
                "paths": {"platformAccessFile": str(access_file)},
                "global": {
                    "admin": {
                        "username": "admin",
                        "password": "custom-password",
                    },
                },
                "globalExtensions": {"enabled": False},
            }
            state = {
                "stages": {
                    "installGlobal": {"status": "success"},
                    "verify": {"status": "success"},
                },
            }

            result = MODULE.run_notify_global(
                values,
                state,
                state_file,
                Namespace(yes=True, dry_run=False),
            )

        self.assertEqual(result["status"], "success")
        self.assertIn("default-admin-credentials-required", result["blockers"])
        self.assertNotIn("custom-password", str(state))
        notify.assert_called_once()

    @patch.object(MODULE.time, "sleep")
    @patch.object(MODULE.time, "monotonic", side_effect=[0, 2])
    @patch.object(MODULE, "run_recorded_command", return_value=command_result(255))
    def test_wait_for_ssh_recovery_times_out(
        self,
        _run_command,
        _monotonic,
        _sleep,
    ):
        values = {
            "execution": {
                "nodeInitSshRecoveryTimeoutSeconds": 2,
                "nodeInitSshRecoveryPollIntervalSeconds": 1,
            },
            "ssh": {"connectTimeout": 1},
        }
        target = {
            "ip": "10.0.0.10",
            "username": "root",
            "port": 22,
            "keyFile": "~/.ssh/id_rsa",
        }

        with self.assertRaisesRegex(TimeoutError, "10.0.0.10"):
            MODULE.wait_for_ssh_recovery(values, [target])


if __name__ == "__main__":
    unittest.main()

class CompletedInstall(unittest.TestCase):
    def test_bad_init_record_must_not_reinitialize(self):
        stages={name:dict(status='success') for name in MODULE.RESUME_STAGE_ORDER}
        stages['initNodes']['status']='failed'
        stages['verify']['status']='failed'
        self.assertEqual(MODULE.resume_stage_from_state({'stages':stages},False),'verify')

    def test_changed_instance_and_collection_time(self):
        node = dict(ip="192.0.2.1", role="worker", instanceID="a")
        self.assertTrue(MODULE.same_nodes([node],[dict(node,validatedAt="later")]))
        self.assertFalse(MODULE.same_nodes([node],[dict(node,instanceID="replacement")]))
        self.assertFalse(MODULE.same_nodes(None,[node]))
