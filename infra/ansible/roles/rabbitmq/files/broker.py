"""Reconcile RabbitMQ through the host-loopback management API."""
import base64
import hashlib
import hmac
import json
import os
import sys
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import build_opener, ProxyHandler, Request


def encoded(value):
    return quote(value, safe="")


class Management:
    def __init__(self, username, password, readonly=False):
        self.readonly = readonly
        self.username = username
        self.password = password
        self.opener = build_opener(ProxyHandler({}))

    def request(self, method, path, body=None):
        if self.readonly and method != "GET":
            raise ValueError(f"Broker drift: {path}")
        auth = base64.b64encode(f"{self.username}:{self.password}".encode()).decode()
        req = Request("http://127.0.0.1:15672/api/" + path, method=method,
                      data=json.dumps(body).encode() if body is not None else None,
                      headers={"Authorization": "Basic " + auth, "Content-Type": "application/json"})
        try:
            with self.opener.open(req, timeout=15) as response:
                raw = response.read()
                return json.loads(raw) if raw else None
        except HTTPError as err:
            if err.code == 404 and method == "GET":
                return None
            raise

    def ensure(self, path, desired):
        actual = self.request("GET", path)
        if actual is not None and all(actual.get(k) == v for k, v in desired.items()):
            return False
        self.request("PUT", path, desired)
        return True


def password_matches(user, password):
    if user.get("hashing_algorithm") != "rabbit_password_hashing_sha256":
        return False
    raw = base64.b64decode(user["password_hash"])
    return hmac.compare_digest(raw[4:], hashlib.sha256(raw[:4] + password.encode()).digest())


def password_hash(password):
    salt = os.urandom(4)
    return base64.b64encode(salt + hashlib.sha256(salt + password.encode()).digest()).decode()


def topology(api, vh):
    """Optional Pilot contract. Refuse incompatible existing queues/exchanges."""
    changed = False
    for name in ("cluster.snapshots", "audit.requests"):
        for dead in (False, True):
            queue = name + (".dlq" if dead else "")
            exchange = name + (".dlx" if dead else ".exchange")
            for path, fields in [
                ("exchanges/" + vh + "/" + exchange, {"type": "direct", "internal": False, "arguments": {}}),
                ("queues/" + vh + "/" + queue, {"arguments": {"x-queue-type": "classic"}})
            ]:
                desired = dict(durable=True, auto_delete=False, **fields)
                actual = api.request("GET", path)
                if actual is None:
                    api.request("PUT", path, desired)
                    changed = True
                elif any(actual[k] != v for k, v in desired.items()):
                    raise ValueError(f"Existing topology differs: {path}")
            path = f"bindings/{vh}/e/{exchange}/q/{queue}"
            if not any(b["routing_key"] == queue and not b["arguments"] for b in api.request("GET", path)):
                api.request("POST", path, {"routing_key": queue, "arguments": {}})
                changed = True
    return changed


def configure(cfg):
    admin, passwords, vh = cfg["admin"], cfg["passwords"], encoded(cfg["vhost"])
    api = Management(admin, passwords[admin], cfg.get("readonly", False))
    try:
        api.request("GET", "whoami")
    except HTTPError as err:
        if err.code != 401 or not cfg["rotate"] or not cfg.get("previous_admin"):
            raise
        api.password = cfg["previous_admin"]
        api.request("GET", "whoami")
    changed = False
    if api.request("GET", "vhosts/" + vh) is None:
        api.request("PUT", "vhosts/" + vh, {})
        changed = True
    if api.request("GET", "users/guest") is not None:
        raise ValueError("Review unexpected guest account before provisioning")
    # RabbitMQ 4.4 omits password_hash from /users/{name}. The authenticated
    # definitions export carries salted verifiers; keep these in process memory.
    identities = {user["name"]: user for user in api.request("GET", "definitions")["users"]}
    for name in [*cfg["users"], admin]:
        path = "users/" + encoded(name)
        current = identities.get(name)
        tags = ["administrator"] if name == admin else []
        if current is None or not password_matches(current, passwords[name]) or current["tags"] != tags:
            if current is not None and not password_matches(current, passwords[name]) and not cfg["rotate"]:
                raise ValueError(f"Credential drift on {name}; rotation required")
            api.request("PUT", path, {"tags": ",".join(tags), "password_hash": password_hash(passwords[name]),
                                      "hashing_algorithm": "rabbit_password_hashing_sha256"})
            changed = True
            if name == admin:
                api.password = passwords[admin]
        rights = {"configure": ".*", "read": ".*", "write": ".*"} if name == admin else {
            "configure": "^$", **cfg["users"][name]}
        changed |= api.ensure(f"permissions/{vh}/{encoded(name)}", rights)
        if name != admin and any(p["vhost"] != cfg["vhost"] for p in api.request("GET", path + "/permissions")):
            raise ValueError(f"Unexpected vhost permissions on {name}")
    if cfg["topology"]:
        changed |= topology(api, vh)
    if cfg.get("readonly"):
        nodes = api.request("GET", "nodes")
        if len(nodes) != 1 or nodes[0]["name"] != "rabbit@rabbitmq":
            raise ValueError("Unexpected broker identity")
        node = nodes[0]
        if node["mem_limit"] != 384 * 1024**2 or node["disk_free_limit"] != 2 * 1024**3:
            raise ValueError("Broker alarm thresholds differ")
        if node["mem_alarm"] or node["disk_free_alarm"]:
            raise ValueError("Broker resource alarm")
    # Do not expire messages silently. Limit named queues and reject new publishes under pressure.
    for dead in (False, True):
        for name in ("cluster.snapshots", "audit.requests"):
            queue = name + (".dlq" if dead else "")
            definition = {"max-length-bytes": 67108864, "overflow": "reject-publish"}
            path = f"policies/{vh}/pilot-{queue}"
            existing = api.request("GET", path) or {}
            existing_dlx = "dead-letter-exchange" in existing.get("definition", {})
            if not dead and (cfg["topology"] or existing_dlx):
                definition.update({"dead-letter-exchange": name + ".dlx", "dead-letter-routing-key": name + ".dlq"})
            policy = {"pattern": "^" + queue.replace(".", "[.]") + "$", "apply-to": "queues",
                      "priority": 10, "definition": definition}
            changed |= api.ensure(path, policy)
    return changed


if __name__ == "__main__":
    print("changed" if configure(json.load(sys.stdin)) else "ok")
