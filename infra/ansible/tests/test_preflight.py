"""Regression tests for bootstrap ownership and persistent swap handling."""

import json
from pathlib import Path
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml
from jinja2 import Environment

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE / "roles/preflight/files"))
import inspect_node  # noqa: E402


class NodeTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.file("/etc/machine-id", "a" * 32)
        self.file("/sys/class/dmi/id/product_uuid", "1" * 36)
        self.packages = []
        self.active = False
        self.routes = [{"dst": "default"}, {"dst": "10.100.10.0/24"}]

    def file(self, path, content=""):
        dest = self.root / path.lstrip("/")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content)

    def inspect(self, service="10.96.0.0/16"):
        def run(*args):
            if args[:4] == ("ip", "-j", "-4", "addr"):
                return json.dumps([{"addr_info": [{"local": "10.100.10.11"}], "mtu": 1500, "ifname": "eth0"}])
            if args[0] == "ip":
                return json.dumps(self.routes)
            if args[0] == "dpkg-query":
                return "\n".join(self.packages)
            return "6.1.0" if args[-1] == "-r" else "x86_64"

        with patch.object(inspect_node, "Path", side_effect=lambda p: self.root / p.lstrip("/")), \
             patch.object(inspect_node, "output", side_effect=run), \
             patch.object(inspect_node.subprocess, "run") as systemctl:
            systemctl.return_value.returncode = 0 if self.active else 3
            return inspect_node.inspect("/etc/pilot", "10.100.10.11", "worker", "10.100.10.0/24",
                                        "10.200.20.0/24", "10.244.0.0/16", service)

    def test_clean(self):
        self.assertFalse(self.inspect()["joined"])

    def test_partial_pki(self):
        self.file("/etc/kubernetes/pki/ca.key")
        with self.assertRaisesRegex(ValueError, "Partial"):
            self.inspect()

    def test_unowned_runtime(self):
        for active, packages in [(True, []), (False, ["containerd.io installed"])]:
            with self.subTest(active=active):
                self.active, self.packages = active, packages
                with self.assertRaisesRegex(ValueError, "unmanaged containerd"):
                    self.inspect()

    def test_address_plan(self):
        with self.assertRaisesRegex(ValueError, "Overlapping"):
            self.inspect("10.96.0.0/12")

    def test_conflicting_route(self):
        self.routes.append({"dst": "10.244.1.0/24", "dev": "eth0"})
        with self.assertRaisesRegex(ValueError, "route conflicts"):
            self.inspect()

    def test_registered_worker_custom_marker(self):
        for path in ("/etc/kubernetes/kubelet.conf", "/var/lib/kubelet/config.yaml",
                     "/etc/kubernetes/pki/ca.crt", "/etc/pilot/worker-managed"):
            self.file(path)
        self.routes.append({"dst": "10.244.1.0/26", "dev": "vxlan.calico"})
        self.assertTrue(self.inspect()["joined"])


class SwapTest(unittest.TestCase):
    def test_systemctl_swap_unit_results(self):
        tasks = yaml.safe_load((BASE / "roles/common/tasks/main.yml").read_text())
        task = next(t for t in tasks if t.get("register") == "common_swap_units")
        failed = Environment().compile_expression(task["failed_when"])
        for rc, stdout, stderr, expected in [
            (1, "", "", False),
            (0, "", "", False),
            (0, "dev-zram0.swap enabled enabled", "", False),
            (1, "", "Failed to list unit files: Access denied", True),
            (1, "partial output", "", True),
            (2, "", "", True),
        ]:
            with self.subTest(rc=rc, stdout=stdout, stderr=stderr):
                result = {"rc": rc, "stdout": stdout, "stderr": stderr}
                self.assertEqual(failed(common_swap_units=result), expected)

    def test_blank_lines_and_second_run(self):
        tasks = yaml.safe_load((BASE / "roles/common/tasks/main.yml").read_text())
        task = next(t for t in tasks if t["name"] == "Disable persistent fstab swap entries")
        args = task["ansible.builtin.replace"]
        pattern = re.compile(args["regexp"], re.MULTILINE)
        original = "/dev/vda / ext4 defaults 0 1\n\n/swapfile none swap sw 0 0\n"
        first = pattern.sub(args["replace"], original)
        self.assertIn("\n\n# KubeSentinel swap disabled: /swapfile", first)
        self.assertEqual(first, pattern.sub(args["replace"], first))
