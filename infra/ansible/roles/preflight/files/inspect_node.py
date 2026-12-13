"""Read host state and reject ambiguous bootstrap or network configurations."""

import hashlib
import ipaddress
import json
from pathlib import Path
import shutil
import socket
import subprocess
import sys


def output(*args: str) -> str:
    return subprocess.check_output(args, text=True).strip()


def inspect(config_dir: str, address: str, role: str, *cidrs: str) -> dict:
    subnet, vpn, pods, services = networks = [ipaddress.IPv4Network(c) for c in cidrs]
    for index, network in enumerate(networks):
        if any(network.overlaps(other) for other in networks[index + 1:]):
            raise ValueError(f"Overlapping Pilot CIDR {network}")
    if ipaddress.IPv4Address(address) not in subnet:
        raise ValueError("Node IP outside Pilot subnet")
    links = json.loads(output("ip", "-j", "-4", "addr"))
    selected = [link for link in links if any(a["local"] == address for a in link["addr_info"])]
    if len(selected) != 1:
        raise ValueError("Expected private IP on exactly one interface")
    link = selected[0]
    control = role == "control_plane"
    kube = Path("/etc/kubernetes")
    required = [kube / "kubelet.conf", Path("/var/lib/kubelet/config.yaml"), kube / "pki/ca.crt"]
    if control:
        required += [kube / "admin.conf", Path("/var/lib/etcd/member"),
                     *(kube / f"manifests/{name}.yaml" for name in
                       ("etcd", "kube-apiserver", "kube-scheduler", "kube-controller-manager"))]
    evidence = any(p.exists() for p in required) or any(
        any(path.glob(pattern)) for path, pattern in [
            (kube, "*.conf"), (kube / "pki", "*"), (kube / "manifests", "*"),
            (Path("/var/lib/etcd"), "*"), (Path("/etc/cni/net.d"), "*.conf*"), (Path("/var/lib/kubelet/pki"), "*")])
    joined = all(p.exists() for p in required)
    if evidence and not joined:
        raise ValueError("Partial kubeadm/CNI state. Inspect kubelet, manifests, PKI and etcd before retry.")
    if joined and not (Path(config_dir) / ("kubeadm-init.yaml" if control else "worker-managed")).is_file():
        raise ValueError("Existing cluster outside this installation. Review ownership.")
    if not control and (kube / "admin.conf").exists():
        raise ValueError("Worker contains control-plane credentials")
    runtime = Path("/etc/containerd/config.toml")
    if runtime.exists() and not runtime.read_text().startswith("# Managed by KubeSentinel"):
        if not (Path(config_dir) / "containerd-package").is_file():
            raise ValueError("Existing unmanaged containerd configuration")
        # Resume after .deb unpack only if the vendor conffile is byte-identical.
        conffiles = output("dpkg-query", "-W", "-f=${Conffiles}", "containerd.io")
        digest = hashlib.md5(runtime.read_bytes(), usedforsecurity=False).hexdigest()
        if not any(line.split() == [str(runtime), digest] for line in conffiles.splitlines()):
            raise ValueError("Runtime configuration differs from the packaged conffile")
    installed = output("dpkg-query", "-W", "-f=${binary:Package} ${db:Status-Status}\\n").splitlines()
    runtime_owned = (Path(config_dir) / "containerd-package").is_file()
    if not runtime_owned and ("containerd.io installed" in installed or
                              subprocess.run(["systemctl", "is-active", "--quiet", "containerd"]).returncode == 0):
        raise ValueError("Existing unmanaged containerd installation or service")
    if any(line in ("containerd installed", "docker.io installed", "docker-ce installed") for line in installed):
        raise ValueError("Conflicting container runtime package")
    routes = json.loads(output("ip", "-j", "-4", "route", "show", "table", "main"))
    if not any(r.get("dst") == "default" for r in routes):
        raise ValueError("Missing IPv4 default route")
    for route in routes:
        dst = route.get("dst", "default")
        if dst == "default":
            continue
        network = ipaddress.IPv4Network(dst, strict=False)
        if joined and network.subnet_of(pods) and (
            route.get("dev", "").startswith(("cali", "vxlan.calico")) or route.get("type") == "blackhole"
        ):
            continue
        if any(network.overlaps(block) for block in (pods, services)):
            raise ValueError(f"Host route conflicts with cluster CIDR: {dst}")
    return {
        "joined": joined, "hostname": socket.gethostname(), "interface": link["ifname"],
        "mtu": link["mtu"], "machine": Path("/etc/machine-id").read_text().strip(),
        "uuid": Path("/sys/class/dmi/id/product_uuid").read_text().strip().lower(),
        "disk_gib": min(shutil.disk_usage(p).free for p in ("/", "/var/lib")) // (2 ** 30),
        "kernel": output("uname", "-r"), "arch": output("uname", "-m"),
        "packages": [line for line in installed if line.split()[0] in
                     ("containerd.io", "kubelet", "kubectl", "kubeadm")],
    }


if __name__ == "__main__":
    print(json.dumps(inspect(*sys.argv[1:])))
