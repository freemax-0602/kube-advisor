"""Tests for saved Terraform outputs. No remote host or cloud client is used."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE / "scripts"))
from generate_inventory import build_inventory  # noqa: E402


class InventoryTest(unittest.TestCase):
    def setUp(self):
        self.data = json.loads((BASE / "tests/fixtures/terraform-output.json").read_text())
        self.hosts = self.data["hosts"]["value"]

    def test_group_contract(self):
        groups = build_inventory(self.data)["all"]["children"]
        self.assertEqual(set(groups["kubernetes"]["children"]), {"workers", "control_plane"})
        self.assertEqual(set(groups["infrastructure"]["hosts"]), {"infra-01"})
        node = groups["kubernetes"]["children"]["workers"]["hosts"]["k8s-worker-01"]
        self.assertEqual(node["ansible_host"], self.hosts["k8s-worker-01"]["private_ip"])
        self.assertIn("ansible@192.0.2.20:22", node["ansible_ssh_common_args"])

    def test_private_bastion(self):
        bastion = self.hosts["infra-01"]
        self.data["jump_host"]["value"] = bastion["ansible_host"] = bastion["private_ip"]
        bastion["ansible_user"] = "pilot"
        inventory = build_inventory(self.data)
        self.assertIn("pilot@10.100.10.20:22", json.dumps(inventory))

    def test_ignores_untrusted_ssh_options(self):
        self.hosts["k8s-worker-01"]["ansible_ssh_common_args"] = "untrusted"
        self.assertNotIn("untrusted", json.dumps(build_inventory(self.data)))

    def test_missing_output(self):
        del self.data["groups"]
        with self.assertRaises(KeyError):
            build_inventory(self.data)

    def test_missing_worker(self):
        self.data["groups"]["value"]["worker"] = []
        with self.assertRaises(ValueError):
            build_inventory(self.data)

    def test_null_endpoint(self):
        self.data["jump_host"]["value"] = None
        with self.assertRaises(ValueError):
            build_inventory(self.data)

    def test_duplicate_ip(self):
        worker = self.hosts["k8s-worker-01"]
        worker["ansible_host"] = worker["private_ip"] = self.hosts["k8s-control-01"]["private_ip"]
        with self.assertRaises(ValueError):
            build_inventory(self.data)

    def test_malformed_user(self):
        self.hosts["infra-01"]["ansible_user"] = "ansible -o invalid"
        with self.assertRaises(ValueError):
            build_inventory(self.data)

    def test_wrong_role(self):
        self.hosts["infra-01"]["role"] = "worker"
        with self.assertRaises(ValueError):
            build_inventory(self.data)

    def test_foreign_jump(self):
        self.data["jump_host"]["value"] = self.hosts["infra-01"]["ansible_host"] = "192.0.2.8"
        with self.assertRaises(ValueError):
            build_inventory(self.data)

    def test_preserves_destination_on_error(self):
        with tempfile.TemporaryDirectory() as directory:
            source, dest = (Path(directory) / name for name in ("input.json", "hosts.yml"))
            source.write_text("{}")
            dest.write_text("old")
            result = subprocess.run([sys.executable, str(BASE / "scripts/generate_inventory.py"),
                                     str(source), str(dest)], capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(dest.read_text(), "old")
