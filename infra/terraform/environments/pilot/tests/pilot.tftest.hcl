# Every run is plan-only and inherits this mocked provider.
mock_provider "yandex" {
  override_during = plan
  mock_resource "yandex_vpc_gateway" {
    defaults = { id = "mock-gateway" }
  }
  mock_resource "yandex_vpc_route_table" {
    defaults = { id = "mock-route-table" }
  }
}

override_resource {
  target          = yandex_vpc_address.infra
  override_during = plan
  values = {
    external_ipv4_address = { address = "203.0.113.15" }
  }
}

variables {
  bootstrap_ssh_enabled = false
  trusted_ssh_cidr      = null
  admin_user            = "ansible"
  cloud_id              = "test-cloud"
  folder_id             = "test-folder"
  image_id              = "test-debian-12"
  ssh_public_key        = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA test"
}

run "bootstrap_inventory_and_security" {
  command = plan
  variables {
    bootstrap_ssh_enabled = true
    trusted_ssh_cidr      = "192.0.2.42/32"
    wireguard_peer_cidrs  = ["198.51.100.12/32"]
  }

  assert {
    condition     = yandex_vpc_address.infra.external_ipv4_address[0].zone_id == var.zone
    error_message = "Reserve the static IPv4 in the same zone as the Pilot instances."
  }
  assert {
    condition = { for name, host in output.hosts : name => host.private_ip } == {
      k8s-control-01 = "10.100.10.10", k8s-worker-01 = "10.100.10.11", infra-01 = "10.100.10.20"
    }
    error_message = "Pilot private addresses or hostnames changed."
  }
  assert {
    condition = output.hosts["infra-01"].public_ip == "203.0.113.15" && output.jump_host == "203.0.113.15" && alltrue([
      for name in ["k8s-control-01", "k8s-worker-01"] :
      output.hosts[name].public_ip == null && output.hosts[name].ansible_host == output.hosts[name].private_ip &&
      output.hosts[name].ansible_ssh_common_args == "-o ProxyJump=ansible@203.0.113.15"
    ])
    error_message = "Only infra-01 should use the reserved address, with private SSH through it."
  }
  assert {
    condition = output.groups == {
      control_plane = ["k8s-control-01"]
      worker        = ["k8s-worker-01"]
      infra         = ["infra-01"]
    }
    error_message = "Inventory must preserve role membership."
  }
  assert {
    condition = { for host, vm in local.nodes : host => [vm.cores, vm.memory_gb, vm.disk_gb] } == {
      k8s-control-01 = [2, 4, 40]
      k8s-worker-01  = [4, 8, 60]
      infra-01       = [2, 4, 40]
    }
    error_message = "Pilot instance profiles changed."
  }
  assert {
    condition = (
      toset(keys(local.policies.infra.ingress)) == toset(["collector-amqps", "bootstrap-ssh", "wireguard"]) &&
      local.policies.infra.ingress.bootstrap-ssh.port == 22 && one(local.policies.infra.ingress.bootstrap-ssh.cidrs) == var.trusted_ssh_cidr &&
      local.policies.infra.ingress.wireguard.port == 51820 && toset(local.policies.infra.ingress.wireguard.cidrs) == var.wireguard_peer_cidrs &&
      local.policies.infra.ingress.collector-amqps.port == 5671 && toset(local.policies.infra.ingress.collector-amqps.cidrs) == toset(["10.100.10.10/32", "10.100.10.11/32"])
    )
    error_message = "Infra ingress must be limited to trusted SSH, designated peers and cluster publishers."
  }
}

run "vpn_inventory_and_security" {
  command = plan
  variables {
    wireguard_peer_cidrs = ["198.51.100.12/32"]
  }
  assert {
    condition = !contains(keys(local.policies.infra.ingress), "bootstrap-ssh") && contains(keys(local.policies.infra.ingress), "wireguard") && alltrue([
      for rule in values(local.policies.infra.ingress) : rule.port != 22
    ])
    error_message = "Disabling bootstrap must remove external SSH and retain configured WireGuard access."
  }
  assert {
    condition     = output.jump_host == "10.100.10.20" && output.hosts["infra-01"].ansible_host == output.jump_host && output.hosts["k8s-control-01"].ansible_ssh_common_args == "-o ProxyJump=ansible@10.100.10.20"
    error_message = "Private administration must use the VPN-reachable jump address."
  }
}

run "reject_overlapping_services" {
  command = plan
  variables {
    address_plan = { subnet = "10.100.10.0/24", vpn = "10.200.20.0/24", pods = "10.244.0.0/16", services = "10.96.0.0/12" }
  }
  expect_failures = [var.address_plan]
}

run "reject_public_ssh" {
  command = plan
  variables {
    bootstrap_ssh_enabled = true
    trusted_ssh_cidr      = "0.0.0.0/0"
  }
  expect_failures = [var.trusted_ssh_cidr]
}

run "reject_missing_ssh_source" {
  command = plan
  variables {
    bootstrap_ssh_enabled = true
  }
  expect_failures = [var.trusted_ssh_cidr]
}

run "network_routes" {
  command = plan
  module { source = "./modules/network" }
  variables {
    zone         = "ru-central1-d"
    network_name = "test-vpc"
    subnet_name  = "test-subnet"
    subnet_cidr  = "10.100.10.0/24"
  }
  assert {
    condition     = yandex_vpc_subnet.this.zone == var.zone
    error_message = "Create the subnet in the requested zone."
  }
  assert {
    condition = (
      yandex_vpc_subnet.this.route_table_id == yandex_vpc_route_table.egress.id &&
      one(yandex_vpc_route_table.egress.static_route).destination_prefix == "0.0.0.0/0" &&
      one(yandex_vpc_route_table.egress.static_route).gateway_id == yandex_vpc_gateway.egress.id
    )
    error_message = "The subnet needs a default route to its shared egress gateway."
  }
}

run "private_vm_bootstrap" {
  command = plan
  module { source = "./modules/compute" }
  variables {
    name               = "test-node"
    hostname           = "test-node"
    admin_user         = "ansible"
    zone               = "ru-central1-d"
    platform_id        = "standard-v3"
    resources          = { cores = 4, memory_gb = 8, core_fraction = 100 }
    boot_disk          = { size_gb = 60, type = "network-ssd", image_id = "test-debian-12" }
    subnet_id          = "test-subnet"
    private_ip         = "10.100.10.11"
    security_group_ids = ["test-worker-sg"]
  }
  assert {
    condition = (
      !yandex_compute_instance.this.network_interface[0].nat && !yandex_compute_instance.this.scheduling_policy[0].preemptible &&
      yandex_compute_instance.this.zone == var.zone &&
      toset(yandex_compute_instance.this.network_interface[0].security_group_ids) == toset(var.security_group_ids) &&
      yandex_compute_instance.this.resources[0].cores == 4 && yandex_compute_instance.this.resources[0].memory == 8 && yandex_compute_instance.this.resources[0].core_fraction == 100 &&
      yandex_compute_instance.this.boot_disk[0].initialize_params[0].image_id == var.boot_disk.image_id &&
      yandex_compute_instance.this.boot_disk[0].initialize_params[0].type == "network-ssd" && yandex_compute_instance.this.boot_disk[0].initialize_params[0].size == 60
    )
    error_message = "VM arguments must reach the provider resource."
  }
  assert {
    condition = (
      yamldecode(yandex_compute_instance.this.metadata["user-data"]).disable_root &&
      !yamldecode(yandex_compute_instance.this.metadata["user-data"]).ssh_pwauth &&
      yamldecode(yandex_compute_instance.this.metadata["user-data"]).hostname == var.hostname &&
      yamldecode(yandex_compute_instance.this.metadata["user-data"]).users[0].name == var.admin_user &&
      one(yamldecode(yandex_compute_instance.this.metadata["user-data"]).users[0].ssh_authorized_keys) == var.ssh_public_key &&
      one(yamldecode(yandex_compute_instance.this.metadata["user-data"]).packages) == "python3" &&
      strcontains(yamldecode(yandex_compute_instance.this.metadata["user-data"]).write_files[0].content, "PermitRootLogin no")
    )
    error_message = "Rendered cloud-config must create the key-only admin and prepare Python 3."
  }
}
