locals {
  jump_host = var.bootstrap_ssh_enabled ? module.compute["infra-01"].public_ip : module.compute["infra-01"].private_ip
}

output "hosts" {
  description = "Inventory host variables keyed by hostname. After bootstrap infra-01 is reached over WireGuard."
  value = {
    for name, vm in module.compute : name => {
      role                    = local.nodes[name].role
      instance_id             = vm.instance_id
      fqdn                    = vm.fqdn
      private_ip              = vm.private_ip
      public_ip               = vm.public_ip
      ansible_host            = name == "infra-01" ? local.jump_host : vm.private_ip
      ansible_user            = var.admin_user
      ansible_ssh_common_args = name == "infra-01" ? "" : "-o ProxyJump=${var.admin_user}@${local.jump_host}"
    }
  }
}

output "groups" {
  description = "Inventory groups mapped to their hostnames."
  value       = { for name, node in local.nodes : node.role => name... }
}

output "jump_host" {
  description = "Active SSH entry address."
  value       = local.jump_host
}

output "network" {
  description = "Pilot VPC resource IDs."
  value       = module.network
}
