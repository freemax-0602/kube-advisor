resource "yandex_vpc_network" "this" {
  name   = var.network_name
  labels = var.labels
}

resource "yandex_vpc_gateway" "egress" {
  name   = "${var.network_name}-nat"
  labels = var.labels
  shared_egress_gateway {}
}

resource "yandex_vpc_route_table" "egress" {
  name       = "${var.network_name}-egress"
  network_id = yandex_vpc_network.this.id
  labels     = var.labels

  static_route {
    destination_prefix = "0.0.0.0/0"
    gateway_id         = yandex_vpc_gateway.egress.id
  }
}

resource "yandex_vpc_subnet" "this" {
  name           = var.subnet_name
  network_id     = yandex_vpc_network.this.id
  zone           = var.zone
  v4_cidr_blocks = [var.subnet_cidr]
  route_table_id = yandex_vpc_route_table.egress.id
  labels         = var.labels
}
