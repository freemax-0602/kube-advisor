"""Offline regression tests for the infrastructure deployment guards."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

ROLES = Path(__file__).resolve().parents[1] / "roles"


def load(role, module):
    spec = importlib.util.spec_from_file_location(module, ROLES / role / "files" / (module + ".py"))
    obj = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(obj)
    return obj


storage = load("infrastructure_compose", "storage")
broker = load("rabbitmq", "broker")
images = load("infrastructure_compose", "image_tag")


class DatabaseTests(unittest.TestCase):
    def test_scram_verifier_matches_only_expected_password(self):
        database = load("postgresql", "database")
        saved = database.verifier("synthetic-secret")
        self.assertTrue(database.matches("synthetic-secret", saved))
        self.assertFalse(database.matches("different-input", saved))
        self.assertFalse(database.matches("synthetic-secret", None))
        self.assertFalse(database.matches("synthetic-secret", "md5unsupported"))
        self.assertNotEqual(saved, database.verifier("synthetic-secret"))


class VolumeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        (self.root / "state").mkdir()
        self.volumes = {}

        def docker(*args):
            if args[:2] == ("volume", "ls"):
                return "\n".join(self.volumes)
            if args[:2] == ("volume", "create"):
                _, owner = args[-2].split("=")
                self.volumes[args[-1]] = owner
                return args[-1]
            if args[:2] == ("volume", "inspect"):
                return json.dumps([{"Labels": {"io.kubesentinel.volume-owner": self.volumes[args[-1]]},
                                    "Driver": "local"}])
            raise AssertionError(args)

        mock = patch.object(storage, "docker", docker)
        mock.start()
        self.addCleanup(mock.stop)

    def test_repeat_and_project_identity(self):
        self.assertTrue(storage.ensure(self.root, "pilot"))
        self.assertFalse(storage.ensure(self.root, "pilot"))
        with self.assertRaisesRegex(RuntimeError, "identity"):
            storage.ensure(self.root, "renamed")
        self.assertEqual(len(self.volumes), 2)

    def test_lost_storage_is_not_recreated(self):
        storage.ensure(self.root, "pilot")
        self.volumes.pop("pilot_rabbitmq_data")
        with self.assertRaisesRegex(RuntimeError, "missing"):
            storage.ensure(self.root, "pilot")
        self.assertNotIn("pilot_rabbitmq_data", self.volumes)

    def test_foreign_volume(self):
        self.volumes["pilot_postgresql_data"] = "someone-else"
        with self.assertRaisesRegex(RuntimeError, "ownership"):
            storage.ensure(self.root, "pilot")


class BrokerTests(unittest.TestCase):
    def test_salted_password_comparison(self):
        stored = {"hashing_algorithm": "rabbit_password_hashing_sha256",
                  "password_hash": broker.password_hash("fixture")}
        self.assertTrue(broker.password_matches(stored, "fixture"))
        self.assertFalse(broker.password_matches(stored, "other"))

    def test_readonly_never_mutates(self):
        with self.assertRaisesRegex(ValueError, "drift"):
            broker.Management("test", "fixture", readonly=True).request("PUT", "vhosts/test", {})

    def test_disabling_topology_preserves_previous_dlx(self):
        api = Mock()
        identity = {"tags": ["administrator"], "hashing_algorithm": "rabbit_password_hashing_sha256",
                    "password_hash": broker.password_hash("fixture")}
        def get(method, path):
            self.assertEqual(method, "GET")
            if path == "users/guest":
                return None
            if path == "definitions":
                return {"users": [dict(name="admin", **identity)]}
            if path.startswith("policies/") and not path.endswith(".dlq"):
                return {"definition": {"dead-letter-exchange": "cluster.snapshots.dlx"}}
            return {}
        api.request.side_effect = get
        api.ensure.return_value = False
        with patch.object(broker, "Management", return_value=api):
            self.assertFalse(broker.configure({"admin": "admin", "passwords": {"admin": "fixture"},
                             "users": {}, "rotate": False, "topology": False, "vhost": "/pilot"}))
        for call in api.ensure.call_args_list:
            path, definition = call.args
            if "policies/" in path and not path.endswith(".dlq"):
                self.assertIn("dead-letter-exchange", definition["definition"])


class ImageTests(unittest.TestCase):
    def test_build_inputs(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            config = root / "Dockerfile"
            config.write_text("base")
            tag = images.image_tag(root, "a")
            self.assertEqual(images.image_tag(root, "a"), tag)
            self.assertNotEqual(images.image_tag(root, "b"), tag)
            config.write_text("updated")
            self.assertNotEqual(images.image_tag(root, "a"), tag)
