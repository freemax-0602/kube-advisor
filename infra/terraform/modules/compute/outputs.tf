output "instance_id" {
  description = "Compute instance ID."
  value       = yandex_compute_instance.this.id
}

output "hostname" {
  description = "VM hostname."
  value       = yandex_compute_instance.this.hostname
}

output "fqdn" {
  description = "Cloud-assigned FQDN."
  value       = yandex_compute_instance.this.fqdn
}

output "private_ip" {
  description = "Primary interface IPv4."
  value       = yandex_compute_instance.this.network_interface[0].ip_address
}

output "public_ip" {
  description = "Public IPv4, or null for private instances."
  value       = var.public_ip == null ? null : yandex_compute_instance.this.network_interface[0].nat_ip_address
}
