resource "yandex_vpc_security_group" "role" {
  for_each   = var.policies
  name       = "${var.name_prefix}-${replace(each.key, "_", "-")}"
  network_id = var.network_id
  labels     = merge(var.labels, { role = each.key })

  dynamic "ingress" {
    for_each = each.value.ingress
    content {
      description    = ingress.key
      protocol       = ingress.value.protocol
      port           = ingress.value.port
      v4_cidr_blocks = ingress.value.cidrs
    }
  }

  dynamic "egress" {
    for_each = each.value.egress
    content {
      description    = egress.key
      protocol       = egress.value.protocol
      port           = egress.value.port
      v4_cidr_blocks = egress.value.cidrs
    }
  }
}
