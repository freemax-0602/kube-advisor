"""Read-only preflight for the Pilot bastion. Refuse ambiguous ownership."""
import json
from pathlib import Path
import shutil
import subprocess
import sys


def read(*args):
    return subprocess.check_output(args, text=True).strip()


def main(ip, project):
    expected = {("127.0.0.1", "5432"), (ip, "5671"), ("127.0.0.1", "15672")}
    if Path("/etc/kubernetes/kubelet.conf").exists():
        raise SystemExit("Kubernetes node cannot host this project")
    cfg = Path("/etc/docker/daemon.json")
    if cfg.exists():
        settings = json.loads(cfg.read_text())
        if any(key in settings for key in ("hosts", "allow-direct-routing", "bridge", "default-network-opts",
                                          "userns-remap", "ip6tables", "iptables", "ip-forward-no-drop")):
            raise SystemExit("Review custom Docker networking/identity settings on bastion")
        if settings.get("firewall-backend", "iptables") != "iptables":
            raise SystemExit("Review Docker firewall backend before deploying on the bastion")
    if not (Path("/usr/sbin/iptables").exists() or not shutil.which("docker")):
        raise SystemExit("Review iptables compatibility before starting the existing engine")
    owned = set()
    if shutil.which("docker") and subprocess.run(["systemctl", "is-active", "--quiet", "docker"]).returncode == 0:
        ids = read("docker", "ps", "-aq").split()
        for cid in ids:
            info = json.loads(read("docker", "inspect", cid))[0]
            labels = info["Config"].get("Labels") or {}
            bindings = info["HostConfig"]["PortBindings"] or {}
            ports = {(b["HostIp"], b["HostPort"]) for entries in bindings.values() for b in entries or []}
            service = labels.get("com.docker.compose.service")
            if labels.get("com.docker.compose.project") != project:
                if any(p in {port for _, port in expected} for _, p in ports):
                    raise SystemExit("Another container claims a Pilot port")
                if any(m.get("Name") in {f"{project}_{s}_data" for s in ("postgresql", "rabbitmq")}
                       for m in info["Mounts"]):
                    raise SystemExit("Another container uses Pilot data")
                continue
            if service not in ("postgresql", "rabbitmq"):
                raise SystemExit("Unexpected service in the Pilot Compose project")
            dest = "/var/lib/postgresql/data" if service == "postgresql" else "/var/lib/rabbitmq"
            if not any(m["Destination"] == dest and m.get("Name") == f"{project}_{service}_data"
                       for m in info["Mounts"]):
                raise SystemExit("Existing container uses different storage")
            if labels.get("io.kubesentinel.owner") != project:
                raise SystemExit("Existing Compose project has no Pilot ownership label")
            owned.update(ports)
    for line in read("ss", "-H", "-lnt").splitlines():
        addr, port = line.split()[3].rsplit(":", 1)
        if port in {p for _, p in expected} and (addr, port) not in (owned & expected):
            raise SystemExit(f"Unmanaged listener on port {port}")
    print("infra host preflight OK")


if __name__ == "__main__":
    main(*sys.argv[1:])
