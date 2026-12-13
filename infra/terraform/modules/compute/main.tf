resource "yandex_compute_instance" "this" {
  name        = var.name
  hostname    = var.hostname
  zone        = var.zone
  platform_id = var.platform_id
  labels      = var.labels
  resources {
    cores         = var.resources.cores
    memory        = var.resources.memory_gb
    core_fraction = var.resources.core_fraction
  }
  boot_disk {
    initialize_params {
      image_id = var.boot_disk.image_id
      type     = var.boot_disk.type
      size     = var.boot_disk.size_gb
    }
  }
  scheduling_policy {
    preemptible = false
  }
  network_interface {
    subnet_id          = var.subnet_id
    ip_address         = var.private_ip
    nat                = var.public_ip != null
    nat_ip_address     = var.public_ip == null ? null : var.public_ip.address
    security_group_ids = var.security_group_ids
  }
  metadata = {
    user-data = templatefile("${path.module}/templates/cloud-init.yaml.tftpl", {
      hostname       = var.hostname
      admin_user     = var.admin_user
      ssh_public_key = trimspace(var.ssh_public_key)
    })
  }
}
