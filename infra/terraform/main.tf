module "network" {
  source       = "./modules/network"
  network_name = "kubesentinel-vpc"
  subnet_name  = "kubesentinel-subnet"
  zone         = var.zone
  subnet_cidr  = var.address_plan.subnet
  labels       = local.labels
}

module "security" {
  source      = "./modules/security"
  network_id  = module.network.network_id
  name_prefix = "kubesentinel-pilot"
  policies    = local.policies
  labels      = local.labels
}

resource "yandex_vpc_address" "infra" {
  name = "kubesentinel-pilot-infra"
  external_ipv4_address {
    zone_id = var.zone
  }
  labels = merge(local.labels, { role = "infra" })
}

module "compute" {
  for_each           = local.nodes
  source             = "./modules/compute"
  name               = each.key
  hostname           = each.key
  zone               = var.zone
  platform_id        = "standard-v3"
  resources          = { cores = each.value.cores, memory_gb = each.value.memory_gb, core_fraction = 100 }
  boot_disk          = { size_gb = each.value.disk_gb, type = "network-ssd", image_id = var.image_id }
  subnet_id          = module.network.subnet_id
  private_ip         = local.host_ips[each.key]
  public_ip          = each.value.role == "infra" ? { address = yandex_vpc_address.infra.external_ipv4_address[0].address } : null
  security_group_ids = [module.security.security_group_ids[each.value.role]]
  admin_user         = var.admin_user
  ssh_public_key     = var.ssh_public_key
  labels             = merge(local.labels, { role = each.value.role })
}
