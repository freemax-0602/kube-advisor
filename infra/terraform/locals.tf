locals {
  labels = { project = "kubesentinel", environment = "pilot" }
  nodes = {
    k8s-control-01 = { role = "control_plane", offset = 10, cores = 2, memory_gb = 4, disk_gb = 40 }
    k8s-worker-01  = { role = "worker", offset = 11, cores = 4, memory_gb = 8, disk_gb = 60 }
    infra-01       = { role = "infra", offset = 20, cores = 2, memory_gb = 4, disk_gb = 40 }
  }
  host_ips      = { for host, node in local.nodes : host => cidrhost(var.address_plan.subnet, node.offset) }
  role_cidrs    = { for host, node in local.nodes : node.role => "${local.host_ips[host]}/32" }
  cluster_cidrs = [local.role_cidrs.control_plane, local.role_cidrs.worker]

  # YC's default DNS resolver is the second usable IPv4 address of the subnet.
  dns_cidrs = ["${cidrhost(var.address_plan.subnet, 2)}/32"]
  common_egress = {
    dns-udp = { protocol = "UDP", port = 53, cidrs = local.dns_cidrs }
    dns-tcp = { protocol = "TCP", port = 53, cidrs = local.dns_cidrs }
    http    = { protocol = "TCP", port = 80, cidrs = ["0.0.0.0/0"] }
    https   = { protocol = "TCP", port = 443, cidrs = ["0.0.0.0/0"] }
  }

  # HTTP egress also covers instance metadata at 169.254.169.254:80.
  via_jump             = { protocol = "TCP", port = 22, cidrs = [local.role_cidrs.infra] }
  to_api               = { protocol = "TCP", port = 6443, cidrs = [local.role_cidrs.control_plane] }
  to_broker            = { protocol = "TCP", port = 5671, cidrs = [local.role_cidrs.infra] }
  to_control_vxlan     = { protocol = "UDP", port = 4789, cidrs = [local.role_cidrs.control_plane] }
  to_worker_vxlan      = { protocol = "UDP", port = 4789, cidrs = [local.role_cidrs.worker] }
  from_control_kubelet = { protocol = "TCP", port = 10250, cidrs = [local.role_cidrs.control_plane] }

  policies = {
    control_plane = {
      ingress = {
        jump-ssh     = local.via_jump
        api          = { protocol = "TCP", port = 6443, cidrs = concat(local.cluster_cidrs, [local.role_cidrs.infra]) }
        kubelet      = local.from_control_kubelet
        vxlan-worker = local.to_worker_vxlan
      }
      egress = merge(local.common_egress, {
        api          = local.to_api
        kubelets     = { protocol = "TCP", port = 10250, cidrs = local.cluster_cidrs }
        vxlan-worker = local.to_worker_vxlan
        amqps        = local.to_broker
      })
    }
    worker = {
      ingress = {
        jump-ssh      = local.via_jump
        kubelet       = local.from_control_kubelet
        vxlan-control = local.to_control_vxlan
      }
      egress = merge(local.common_egress, {
        api           = local.to_api
        vxlan-control = local.to_control_vxlan
        amqps         = local.to_broker
      })
    }
    infra = {
      ingress = merge(
        { collector-amqps = { protocol = "TCP", port = 5671, cidrs = local.cluster_cidrs } },
        var.bootstrap_ssh_enabled ? { bootstrap-ssh = { protocol = "TCP", port = 22, cidrs = [var.trusted_ssh_cidr] } } : {},
        length(var.wireguard_peer_cidrs) > 0 ? { wireguard = { protocol = "UDP", port = 51820, cidrs = sort(var.wireguard_peer_cidrs) } } : {}
      )
      egress = merge(local.common_egress, {
        ssh-nodes = { protocol = "TCP", port = 22, cidrs = local.cluster_cidrs }
        api       = local.to_api
      })
    }
  }
}
