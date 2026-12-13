"""Check locally rendered Pilot files and the output of pinned kubectl kustomize."""

import argparse
import ipaddress
from pathlib import Path
import tomllib

import yaml


def check(directory: Path, manifest: Path) -> None:
    def load(name):
        return list(yaml.safe_load_all((directory / name).read_text()))

    init, cluster, kubelet, proxy = load("kubeadm-init.yaml")
    join, = load("kubeadm-join.yaml")
    runtime = tomllib.loads((directory / "config.toml").read_text())
    assert init["apiVersion"] == join["apiVersion"] == "kubeadm.k8s.io/v1beta4"
    assert init["nodeRegistration"]["criSocket"] == join["nodeRegistration"]["criSocket"]
    assert cluster["kubernetesVersion"] == "v1.31.14"
    assert join["discovery"]["bootstrapToken"]["apiServerEndpoint"] == cluster["controlPlaneEndpoint"]
    assert join["discovery"]["bootstrapToken"]["caCertHashes"][0].startswith("sha256:")
    assert "taints" not in init["nodeRegistration"]  # kubeadm supplies the default control-plane taint.
    assert kubelet["cgroupDriver"] == "systemd" and proxy["mode"] == "iptables"
    assert not ipaddress.ip_network(cluster["networking"]["serviceSubnet"]).overlaps(ipaddress.ip_network("10.100.10.0/24"))
    cri = runtime["plugins"]["io.containerd.grpc.v1.cri"]
    assert runtime["version"] == 2 and cri["sandbox_image"] == "registry.k8s.io/pause:3.10"
    assert cri["containerd"]["runtimes"]["runc"]["options"]["SystemdCgroup"]
    objects = {(obj["kind"], obj["metadata"]["name"]): obj for obj in yaml.safe_load_all(manifest.read_text()) if obj}
    assert ("CustomResourceDefinition", "ippools.crd.projectcalico.org") in objects
    config = objects["ConfigMap", "calico-config"]["data"]
    assert config["veth_mtu"] == "1450" and config["calico_backend"] == "vxlan" and config["typha_service_name"] == "none"
    ds = objects["DaemonSet", "calico-node"]["spec"]["template"]["spec"]
    env = {item["name"]: item.get("value") for item in ds["containers"][0]["env"]}
    assert env["CALICO_IPV4POOL_CIDR"] == cluster["networking"]["podSubnet"]
    assert env["CALICO_IPV4POOL_VXLAN"] == "Always" and env["CALICO_IPV4POOL_IPIP"] == "Never"
    assert env["IP_AUTODETECTION_METHOD"] == "kubernetes-internal-ip"
    assert all(c["image"].endswith(":v3.29.7") for c in ds["initContainers"] + ds["containers"])
    pods = {o["metadata"]["name"]: o for o in load("workloads.yml") if o["kind"] == "Pod"}
    assert set(pods) == {"cross", "server", "local"}
    assert pods["cross"]["spec"]["tolerations"][0]["effect"] == "NoSchedule"
    assert pods["cross"]["spec"]["nodeSelector"] != pods["server"]["spec"]["nodeSelector"]
    assert pods["local"]["spec"]["nodeSelector"] == pods["server"]["spec"]["nodeSelector"]
    policy, = load("policy.yml")
    assert policy["spec"]["podSelector"]["matchLabels"] == pods["server"]["metadata"]["labels"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args()
    check(args.directory, args.manifest)
