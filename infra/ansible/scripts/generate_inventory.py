"""Generate a private Pilot inventory from saved Terraform JSON outputs."""

import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import tempfile


def ipv4(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("Expected an IPv4 string")
    return str(ipaddress.IPv4Address(value))


def build_inventory(outputs: dict) -> dict:
    """Validate the Terraform contract before deriving any SSH arguments."""
    hosts = outputs["hosts"]["value"]
    groups = outputs["groups"]["value"]
    jump = ipv4(outputs["jump_host"]["value"])
    role_groups = {"control_plane": "control_plane", "worker": "workers", "infra": "infrastructure"}
    if set(groups) != set(role_groups) or len(hosts) != 3:
        raise ValueError("Pilot requires one control plane, one worker and one bastion")
    result = {}
    addresses = set()
    for role, group in role_groups.items():
        members = groups[role]
        if not isinstance(members, list) or len(members) != 1:
            raise ValueError(f"Expected one host in {role}")
        name = members[0]
        if not re.fullmatch(r"[a-z][a-z0-9-]{0,61}[a-z0-9]", name) or name in {*role_groups.values(), "all", "ungrouped", "kubernetes"}:
            raise ValueError("Invalid inventory hostname")
        host = hosts[name]
        private = ipv4(host["private_ip"])
        address = jump if role == "infra" else private
        if private in addresses or host["ansible_host"] != address or host["role"] != role:
            raise ValueError(f"Inconsistent host fields for {name}")
        if role == "infra" and jump not in (private, host.get("public_ip")):
            raise ValueError("Jump endpoint must belong to the infrastructure VM")
        if role != "infra" and host.get("public_ip"):
            raise ValueError("Kubernetes node has a public IP")
        addresses.add(private)
        user = host["ansible_user"]
        if not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", user):
            raise ValueError("Invalid SSH user")
        values = {"ansible_host": address, "private_ip": private, "ansible_user": user, "ansible_port": 22}
        result[group] = {"hosts": {name: values}}
    bastion = next(iter(result["infrastructure"]["hosts"].values()))
    via = f"-o StrictHostKeyChecking=yes -o ProxyJump={bastion['ansible_user']}@{jump}:22"
    for group in ("control_plane", "workers"):
        next(iter(result[group]["hosts"].values()))["ansible_ssh_common_args"] = via
    return {"all": {"children": {
        "kubernetes": {"children": {key: result[key] for key in ("control_plane", "workers")}},
        "infrastructure": result["infrastructure"],
    }}}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    try:
        inventory = build_inventory(json.loads(args.source.read_text()))
        with tempfile.NamedTemporaryFile(mode="w", dir=args.destination.parent, delete=False) as output:
            temp = Path(output.name)
            try:
                json.dump(inventory, output, indent=2)
                output.write("\n")
                output.flush()
                os.replace(temp, args.destination)
            finally:
                temp.unlink(missing_ok=True)
    except (KeyError, TypeError, ValueError, OSError) as exc:
        parser.exit(2, f"Cannot generate inventory: {exc}\n")


if __name__ == "__main__":
    main()
