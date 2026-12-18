#!/usr/bin/env python3
from __future__ import annotations

import argparse
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock


MODULE_PATH = Path(__file__).with_name("ctyun_instance_manager.py")
SPEC = importlib.util.spec_from_file_location("ctyun_instance_manager_under_test", MODULE_PATH)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
import sys
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)


CURRENT_AK = "current-relay-ak"
CURRENT_FINGERPRINT = MODULE.credential_fingerprint(CURRENT_AK)
OTHER_FINGERPRINT = MODULE.credential_fingerprint("other-relay-ak")
CURRENT_AUTH_TOKEN = "sk-exampleteam_sampleuser"
OTHER_AUTH_TOKEN = "sk-foo_bar"


def instance_record(instance_id: str, fingerprint: str = CURRENT_FINGERPRINT) -> dict[str, object]:
    return {
        "instanceID": instance_id,
        "instanceName": f"name-{instance_id}",
        "privateIP": "10.0.0.10",
        "vpcID": "vpc-1",
        "regionID": "region-1",
        "lifecycle": "running",
        "creatorCredentialFingerprint": fingerprint,
        "description": (
            "owner=sampleuser;team=exampleteam;by=ctyun-relay"
            if fingerprint == CURRENT_FINGERPRINT
            else "owner=other;team=other;by=ctyun-relay"
        ),
    }


def write_state(path: Path, records: list[dict[str, object]]) -> None:
    path.write_text(
        json.dumps({"version": 1, "instances": records, "orders": [], "events": []}),
        encoding="utf-8",
    )


class FakeClient:
    calls: list[tuple[object, ...]] = []

    def __init__(self, endpoint: str, ak: str, sk: str, timeout: int = 60):
        self.endpoint = endpoint
        self.ak = ak
        self.sk = sk
        self.timeout = timeout

    def list_instances(self, region_id: str, **kwargs: object) -> dict[str, object]:
        self.calls.append(("list", region_id, kwargs.get("instance_ids")))
        instance_ids = list(kwargs.get("instance_ids") or [])
        ids = instance_ids or ["own-1", "foreign-1"]
        results = []
        for instance_id in ids:
            record = instance_record(str(instance_id), CURRENT_FINGERPRINT if instance_id == "own-1" else OTHER_FINGERPRINT)
            results.append({"instanceID": instance_id, "description": record["description"]})
        return {"returnObj": {"results": results, "totalCount": len(results)}}

    def instance_detail(self, region_id: str, instance_id: str) -> dict[str, object]:
        self.calls.append(("detail", instance_id))
        record = instance_record(instance_id)
        return {"returnObj": {
            "instanceName": record["instanceName"],
            "privateIP": record["privateIP"],
            "vpcID": record["vpcID"],
            "description": record["description"],
            "instanceStatus": "running",
        }}

    def ip_list(self, **kwargs: object) -> dict[str, object]:
        self.calls.append(("ip-list", kwargs.get("region_id"), kwargs.get("vpc_id"), kwargs.get("subnet_id")))
        return {"ips": [], "ipv6": []}

    def instance_status_list(self, region_id: str, instance_ids: list[str]) -> dict[str, object]:
        self.calls.append(("status", tuple(instance_ids)))
        return {"returnObj": {"statusList": []}}

    def batch_stop_instances(self, region_id: str, instance_ids: list[str], force: bool) -> dict[str, object]:
        self.calls.append(("stop", tuple(instance_ids)))
        return {}

    def batch_delete_instances(self, region_id: str, instance_ids: list[str]) -> dict[str, object]:
        self.calls.append(("delete", tuple(instance_ids)))
        return {}


class InstanceOwnershipTests(unittest.TestCase):
    def setUp(self) -> None:
        FakeClient.calls = []

    def list_args(self, state_file: Path, instance_ids: list[str] | None = None) -> argparse.Namespace:
        return argparse.Namespace(
            endpoint="https://relay.example",
            region_id="region-1",
            az_name="",
            project_id="",
            page_no=1,
            page_size=50,
            state="",
            keyword="",
            instance_name="",
            instance_ids=instance_ids or [],
            vpc_id="",
            timeout=60,
            state_file=str(state_file),
            result_file=None,
        )

    def release_args(self, state_file: Path, instance_ids: list[str]) -> argparse.Namespace:
        return argparse.Namespace(
            instance_ids=instance_ids,
            endpoint="https://relay.example",
            region_id="region-1",
            force_stop=False,
            yes=True,
            wait=True,
            poll_interval=0,
            poll_attempts=1,
            release_poll_attempts=1,
            timeout=60,
            state_file=str(state_file),
            result_file=None,
        )

    def patch_client(self, client: type[FakeClient] = FakeClient):
        return [
            mock.patch.object(MODULE, "load_credentials", return_value=(CURRENT_AK, "secret")),
            mock.patch.object(MODULE, "load_account_auth_token", return_value=CURRENT_AUTH_TOKEN),
            mock.patch.object(MODULE, "CtyunRelayClient", client),
        ]

    def test_description_identity_matches_team_owner_and_rejects_other_accounts(self) -> None:
        self.assertTrue(MODULE.resource_description_matches_account("owner=sampleuser;team=exampleteam;by=ctyun-relay", CURRENT_AUTH_TOKEN))
        self.assertFalse(MODULE.resource_description_matches_account("owner=sampleuser;team=other;by=ctyun-relay", CURRENT_AUTH_TOKEN))
        self.assertFalse(MODULE.resource_description_matches_account("owner=sampleuser;team=exampleteam;by=other", CURRENT_AUTH_TOKEN))

    def test_missing_identity_cannot_look_like_zero_instances(self):
        with self.patch_client()[0], mock.patch.object(MODULE, "relay_owner_identity", return_value=""), mock.patch.object(MODULE, "CtyunRelayClient") as client:
            with self.assertRaisesRegex(SystemExit, "无法确认资源归属"):
                MODULE.command_list(self.list_args(Path("missing.json")))
            client.assert_not_called()

    def test_list_queries_api_without_local_state_and_filters_remote_description(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_file = Path(directory) / "missing.json"
            with self.patch_client()[0], self.patch_client()[1], self.patch_client()[2]:
                result = MODULE.command_list(self.list_args(state_file))

            self.assertEqual([item["instanceID"] for item in result["instances"]], ["own-1"])
            self.assertEqual(FakeClient.calls, [("list", "region-1", None)])

    def test_list_explicit_instance_uses_remote_description_without_local_state(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_file = Path(directory) / "missing.json"
            with self.patch_client()[0], self.patch_client()[1], self.patch_client()[2]:
                result = MODULE.command_list(self.list_args(state_file, ["own-1"]))

            self.assertEqual([item["instanceID"] for item in result["instances"]], ["own-1"])
            self.assertEqual(FakeClient.calls, [("list", "region-1", ["own-1"])])

    def test_release_rejects_remote_foreign_description_before_status_or_delete(self) -> None:
        class ForeignDetailClient(FakeClient):
            def instance_detail(self, region_id: str, instance_id: str) -> dict[str, object]:
                response = super().instance_detail(region_id, instance_id)
                response["returnObj"]["description"] = "owner=other;team=other;by=ctyun-relay"
                return response

        with tempfile.TemporaryDirectory() as directory:
            state_file = Path(directory) / "missing.json"
            with self.patch_client(ForeignDetailClient)[0], self.patch_client(ForeignDetailClient)[1], self.patch_client(ForeignDetailClient)[2]:
                with self.assertRaises(SystemExit):
                    MODULE.command_release(self.release_args(state_file, ["foreign-1"]))

            self.assertEqual(FakeClient.calls, [("detail", "foreign-1")])

    def test_release_allows_matching_remote_description_without_local_state_until_status_gate(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_file = Path(directory) / "missing.json"
            with self.patch_client()[0], self.patch_client()[1], self.patch_client()[2]:
                with self.assertRaises(RuntimeError) as context:
                    MODULE.command_release(self.release_args(state_file, ["own-1"]))

            self.assertIn("不适合释放的状态", str(context.exception))
            self.assertEqual(FakeClient.calls, [("detail", "own-1"), ("status", ("own-1",))])

    def test_release_rejects_cached_identity_mismatch_but_not_missing_cache(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_file = Path(directory) / "state.json"
            record = instance_record("own-1")
            record["privateIP"] = "10.0.0.99"
            write_state(state_file, [record])
            with self.patch_client()[0], self.patch_client()[1], self.patch_client()[2]:
                with self.assertRaises(SystemExit):
                    MODULE.command_release(self.release_args(state_file, ["own-1"]))

            self.assertEqual(FakeClient.calls, [("detail", "own-1")])

    def test_release_rejects_uncertain_cached_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_file = Path(directory) / "state.json"
            record = instance_record("own-1")
            record["lifecycle"] = "partial"
            write_state(state_file, [record])
            with self.patch_client()[0], self.patch_client()[1], self.patch_client()[2]:
                with self.assertRaises(SystemExit):
                    MODULE.command_release(self.release_args(state_file, ["own-1"]))

            self.assertEqual(FakeClient.calls, [("detail", "own-1")])

    def test_update_release_creates_optional_cache_record(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_file = Path(directory) / "state.json"
            result = {
                "creatorCredentialFingerprint": CURRENT_FINGERPRINT,
                "details": [{"instanceID": "external-1", "description": "owner=sampleuser;team=exampleteam;by=ctyun-relay"}],
                "finalReleaseStatus": {"external-1": None},
                "deleteResponse": {},
            }
            MODULE.update_state_for_release(str(state_file), result, waited=True)
            persisted = json.loads(state_file.read_text(encoding="utf-8"))
            self.assertEqual(persisted["instances"][0]["instanceID"], "external-1")
            self.assertEqual(persisted["instances"][0]["lifecycle"], "released")

    def test_demo_reservation_scope(self) -> None:
        self.assertEqual(MODULE.reservation_hours("demo-metallb", "demo1", "ACP demo1 MetalLB"), 4.95)
        self.assertEqual(MODULE.reservation_hours("demo-metallb", "demo1", "ACP other MetalLB"), 8)
        self.assertEqual(MODULE.reservation_hours("global", "demo1", "ACP demo1 MetalLB"), 8)

    def test_havip_reservation_requires_at_least_eight_hours(self) -> None:
        MODULE.validate_lease_duration("2099-01-01 00:00:00", minimum_hours=8)
        with self.assertRaisesRegex(RuntimeError, "不足 8 小时"):
            MODULE.validate_lease_duration("2000-01-01 00:00:00", minimum_hours=8)

    def test_havip_lease_validation_accepts_matching_unexpired_ipv4_lease(self) -> None:
        result = MODULE.validate_havip_ip_lease(
            {
                "ips": [{
                    "ip": "10.0.0.100", "state": "leased", "regionID": "region-1",
                    "vpcID": "vpc-1", "subnetID": "subnet-1",
                    "leaseExpireAt": "2099-01-01 00:00:00",
                }]
            },
            ip_address="10.0.0.100", vip_type="v4", region_id="region-1",
            vpc_id="vpc-1", subnet_id="subnet-1",
        )
        self.assertEqual(result["status"], "valid")

    def test_havip_lease_validation_rejects_missing_or_wrong_subnet(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "没有当前账号可用"):
            MODULE.validate_havip_ip_lease(
                {"ips": []}, ip_address="10.0.0.100", vip_type="v4",
                region_id="region-1", vpc_id="vpc-1", subnet_id="subnet-1",
            )
        with self.assertRaisesRegex(RuntimeError, "subnetID=.*期望"):
            MODULE.validate_havip_ip_lease(
                {"ips": [{
                    "ip": "10.0.0.100", "state": "leased", "regionID": "region-1",
                    "vpcID": "vpc-1", "subnetID": "subnet-2",
                    "leaseExpireAt": "2099-01-01 00:00:00",
                }]},
                ip_address="10.0.0.100", vip_type="v4", region_id="region-1",
                vpc_id="vpc-1", subnet_id="subnet-1",
            )

    def test_havip_lease_validation_accepts_ipv6_reserved_entry(self) -> None:
        result = MODULE.validate_havip_ip_lease(
            {"ipv6": [{
                "ip": "2001:db8::100", "state": "reserved", "subnetID": "subnet-1",
                "leaseExpireAt": "2099-01-01T00:00:00+08:00",
            }]},
            ip_address="2001:db8::100", vip_type="v6", region_id="region-1",
            vpc_id="vpc-1", subnet_id="subnet-1",
        )
        self.assertEqual(result["family"], "v6")

    def test_create_state_records_credential_fingerprint(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            state_file = Path(directory) / "state.json"
            result = {
                "creatorCredentialFingerprint": CURRENT_FINGERPRINT,
                "orders": [],
                "instances": [{
                    "instanceID": "own-1",
                    "instanceName": "name-own-1",
                    "privateIP": "10.0.0.10",
                    "instanceStatus": "running",
                    "regionID": "region-1",
                    "vpcID": "vpc-1",
                }],
            }
            MODULE.update_state_for_create(str(state_file), result)
            persisted = json.loads(state_file.read_text(encoding="utf-8"))
            self.assertEqual(persisted["instances"][0]["creatorCredentialFingerprint"], CURRENT_FINGERPRINT)


class HavipBusinessError(unittest.TestCase):
    def test_delete_confirmation_only_for_specific_absence(self):
        client = MODULE.CtyunRelayClient("https://relay.invalid", "test", "test")
        with mock.patch.object(MODULE.urllib.request, "urlopen") as call:
            response = call.return_value.__enter__.return_value
            response.status = 200
            for code, absent in [("Openapi.Havip.NotFound", True), ("Denied", False)]:
                response.read.return_value = json.dumps(dict(statusCode=900, errorCode=code)).encode()
                with self.assertRaises(MODULE.CtyunApiError) as caught:
                    client.havip_show("demo", "sample")
                self.assertEqual(MODULE.havip_is_absent_error(caught.exception), absent)
                caught.exception.path = "/unrelated"
                self.assertFalse(MODULE.havip_is_absent_error(caught.exception))


if __name__ == "__main__":
    unittest.main()

class FirstUse(unittest.TestCase):
    def test_no_prior_jobs(self):
        with mock.patch.dict("os.environ", {"ANTHROPIC_AUTH_TOKEN": CURRENT_AUTH_TOKEN},clear=True):
            self.assertIn("owner=sampleuser",MODULE.resource_description_for_account(
                MODULE.relay_owner_identity(CURRENT_AK)))

    def test_absent_identity(self):
        with mock.patch.dict("os.environ",{},clear=True):
            with self.assertRaises(SystemExit):
                MODULE.resource_description_for_account(MODULE.relay_owner_identity(CURRENT_AK))

    def test_new_ledger_can_be_verified(self):
        with tempfile.TemporaryDirectory() as root:
            file=str(Path(root)/"ledger.json")
            detail=dict(instanceID="fixture",instanceDescription="owner=sampleuser;team=exampleteam;by=ctyun-relay")
            MODULE.update_state_for_create(file,dict(instances=[detail],creatorCredentialFingerprint=CURRENT_FINGERPRINT))
            with mock.patch.dict("os.environ",{"CTYUN_OWNER_LEDGER":file},clear=True):
                self.assertEqual(MODULE.relay_owner_identity(CURRENT_AK),"exampleteam_sampleuser")
                with self.assertRaises(SystemExit):
                    MODULE.relay_owner_identity("another-account")
