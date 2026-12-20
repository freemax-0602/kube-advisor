output "network_id" {
  description = "VPC ID."
  value       = yandex_vpc_network.this.id
}

output "subnet_id" {
  description = "Subnet ID."
  value       = yandex_vpc_subnet.this.id
}

output "gateway_id" {
  description = "NAT gateway ID."
  value       = yandex_vpc_gateway.egress.id
}

output "route_table_id" {
  description = "Egress route table ID."
  value       = yandex_vpc_route_table.egress.id
}
