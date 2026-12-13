"""AC-35/36: fail closed on missing isolation evidence or unapproved models."""

import contextlib
import copy
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))
import isolation_guard as guard


class IsolationGuardTests(unittest.TestCase):
    def setUp(self):
        self.proc = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.proc / "net").mkdir()
        (self.proc / "self").mkdir()
        self.dev = self.proc / "net/dev"
        self.route = self.proc / "net/route"
        self.ipv6_route = self.proc / "net/ipv6_route"
        self.status = self.proc / "self/status"
        self.dev.write_text("Inter-| Receive | Transmit\n face |bytes packets\n lo: 0 0\n")
        self.route.write_text("Iface Destination Gateway Flags RefCnt Use Metric Mask MTU Window IRTT\n")
        self.ipv6_route.write_text(
            "00000000000000000000000000000001 80 00000000000000000000000000000000 00 "
            "00000000000000000000000000000000 00000000 00000000 00000000 80200001 lo\n"
        )
        self.status.write_text("Name:\tpython3\nCapEff:\t0000000000000000\n")

    def test_isolated_proc_allows_loopback(self):
        self.assertEqual(guard.check_container_runtime_isolation(self.proc, uid=1000), [])

    def test_reasons_cover_each_independent_runtime_violation(self):
        with self.dev.open("a") as f:
            f.write(" eth0: 0 0\n")
        with self.route.open("a") as f:
            f.write("eth0 00000000 0100007F 0003 0 0 0 00000000 0 0 0\n")
        with self.ipv6_route.open("a") as f:
            f.write("00000000000000000000000000000000 00 00000000000000000000000000000000 00 "
                    "00000000000000000000000000000000 00000000 00000000 00000000 00000001 eth0\n")
        self.status.write_text("CapEff:\t0000000000000001\n")
        reasons = guard.check_container_runtime_isolation(self.proc, uid=0)
        for name in ("net/dev", "net/route", "net/ipv6_route", "CapEff", "root"):
            self.assertTrue(any(name in reason for reason in reasons), (name, reasons))

    def test_missing_or_malformed_proc_fails_closed_at_cli_and_enforcement(self):
        self.dev.write_text("garbled\n")
        self.ipv6_route.unlink()
        self.status.write_text("CapEff:\t-0\n")
        with patch.object(guard.os, "getuid", return_value=1000), contextlib.redirect_stderr(io.StringIO()) as err:
            with self.assertRaises(SystemExit) as exc:
                guard.enforce_isolation(self.proc)
            self.assertEqual(exc.exception.code, 3)
            self.assertEqual(guard.main(["--proc-root", str(self.proc)]), 3)
        for name in ("net/dev", "net/ipv6_route", "CapEff"):
            self.assertIn(name, err.getvalue())

    def test_docker_inspect_requires_hardening_and_same_network_namespace(self):
        tts = {
            "Id": "tts-id", "Name": "/tts",
            "Config": {"User": "1000:1000"},
            "HostConfig": {"NetworkMode": "none", "CapDrop": ["ALL"],
                           "Privileged": False, "PortBindings": None},
        }
        worker = copy.deepcopy(tts)
        worker["HostConfig"]["NetworkMode"] = "container:tts-id"
        self.assertEqual(guard.check_docker_inspect_hardening(tts, worker), [])
        worker["HostConfig"]["NetworkMode"] = "container:tts"
        self.assertEqual(guard.check_docker_inspect_hardening(tts, worker), [])
        for config, key, value in (
            ("Config", "User", ""), ("Config", "User", "root:1000"),
            ("Config", "User", "00"), ("HostConfig", "NetworkMode", "container:other"),
            ("HostConfig", "Privileged", True), ("HostConfig", "Privileged", None),
            ("HostConfig", "CapDrop", "ALL"), ("HostConfig", "CapAdd", ["NET_ADMIN"]),
            ("HostConfig", "PortBindings", {"50021/tcp": [{}]}),
            ("HostConfig", "PublishAllPorts", True),
            ("HostConfig", "PidMode", "host"),
            ("HostConfig", "IpcMode", "host"),
            ("HostConfig", "UsernsMode", "host"),
            ("HostConfig", "Devices", [{"PathOnHost": "/dev/fuse"}]),
            ("HostConfig", "DeviceRequests", [{"Driver": "nvidia"}]),
            ("HostConfig", "SecurityOpt", ["seccomp=unconfined"]),
            ("HostConfig", "SecurityOpt", ["label=disable"]),
            ("HostConfig", "SecurityOpt", ["label:disable"]),
            ("HostConfig", "Binds", ["/var/run/docker.sock:/var/run/docker.sock:ro"]),
            ("HostConfig", "Binds", ["/run:/run:ro"]),
            ("HostConfig", "Binds", ["/var/lib/docker:/var/lib/docker:ro"]),
        ):
            with self.subTest(key=key, value=value):
                bad = copy.deepcopy(worker)
                bad[config][key] = value
                self.assertTrue(guard.check_docker_inspect_hardening(tts, bad))
        # M-4: tts の Mounts は承認モデル 1 件の ReadOnly のみ許可
        tts_ro = copy.deepcopy(tts)
        tts_ro["Mounts"] = [{"Source": "/models/ok.aivmx", "Destination": "/m/ok.aivmx", "RW": False}]
        self.assertEqual(guard.check_docker_inspect_hardening(tts_ro, worker), [])
        tts_rw = copy.deepcopy(tts)
        tts_rw["Mounts"] = [{"Source": "/models/ok.aivmx", "Destination": "/m/ok.aivmx", "RW": True}]
        self.assertTrue(guard.check_docker_inspect_hardening(tts_rw, worker))
        tts_two = copy.deepcopy(tts)
        tts_two["Mounts"] = [
            {"Source": "/models/a.aivmx", "Destination": "/m/a", "RW": False},
            {"Source": "/models/b.aivmx", "Destination": "/m/b", "RW": False},
        ]
        self.assertTrue(guard.check_docker_inspect_hardening(tts_two, worker))
        self.assertTrue(guard.check_docker_inspect_hardening({}, {}))
        tts["HostConfig"]["NetworkMode"] = "host"
        self.assertTrue(any("tts" in r and "NetworkMode" in r for r in guard.check_docker_inspect_hardening(tts, worker)))

    def test_cli_check_license_exits_0_or_4(self):
        lock = Path(self.enterContext(tempfile.TemporaryDirectory())) / "lock.json"
        model = {"uuid": "11111111-2222-4333-8444-555555555555", "sha256": "a" * 64, "license": "ACML-1.0"}
        lock.write_text(json.dumps({
            "allowed_licenses": ["ACML-1.0", "CC0-1.0"],
            "denied_license_patterns": ["ACML-NC", "NC"],
            "approved_models": [model],
        }))
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(guard.main(["--check-license", "--lock", str(lock), "--meta", json.dumps(model)]), 0)
            self.assertEqual(guard.main(["--check-license", "--lock", str(lock), "--meta", '{"license":"ACML-NC-1.0"}']), 4)
            with self.assertRaises(SystemExit) as cm:
                guard.main(["--check-license", "--tts-inspect", str(lock)])
            self.assertEqual(cm.exception.code, 2)


class ModelLicenseTests(unittest.TestCase):
    def setUp(self):
        self.default_lock = SKILL / "assets/model-licenses.lock.json"
        self.lock = Path(self.enterContext(tempfile.TemporaryDirectory())) / "lock.json"
        self.data = json.loads(self.default_lock.read_text())
        self.model = {"uuid": "11111111-2222-4333-8444-555555555555", "sha256": "a" * 64, "license": "ACML-1.0"}
        self.lock.write_text(json.dumps({**self.data, "approved_models": [self.model]}))

    def test_default_lock_has_no_unverified_approvals(self):
        self.assertEqual(self.data["allowed_licenses"], ["ACML-1.0", "CC0-1.0"])
        self.assertEqual(self.data["denied_license_patterns"], ["ACML-NC", "NC", "AGPL", "PolyForm"])
        self.assertIn("VOICEVOX", self.default_lock.read_text())
        self.assertTrue(guard.check_model_license(self.model, self.default_lock))

    def test_lock_requires_matching_uuid_hash_and_license(self):
        self.assertEqual(guard.check_model_license(self.model, self.lock), [])
        for field, value in [("license", "ACML-NC-1.0"), ("license", "CC0-1.0"),
                             ("uuid", "11111111-2222-4333-8444-555555555556"),
                             ("sha256", "b" * 64), ("sha256", None)]:
            with self.subTest(field=field, value=value):
                reasons = guard.check_model_license({**self.model, field: value}, self.lock)
                self.assertTrue(any(field in r for r in reasons), reasons)

    def test_corrupt_lock_cannot_allow_models_or_expand_license_policy(self):
        model = {**self.model, "license": "GPL-3.0"}
        self.lock.write_text(json.dumps({**self.data, "allowed_licenses": ["GPL-3.0"], "approved_models": [model]}))
        self.assertTrue(guard.check_model_license(model, self.lock))
        for lock in ("{", '[]', '{"approved_models": [null]}'):
            self.lock.write_text(lock)
            self.assertTrue(guard.check_model_license(self.model, self.lock))


if __name__ == "__main__":
    unittest.main()
