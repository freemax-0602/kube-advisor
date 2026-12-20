# Network

Создаёт VPC, зональную IPv4-подсеть, общий NAT Gateway и таблицу с маршрутом `0.0.0.0/0` через этот gateway. Таблица привязывается к подсети. Для VM с собственным публичным адресом Yandex Cloud использует исходящий one-to-one NAT этого интерфейса.

Требования — Terraform `>= 1.9, < 2.0` и Provider `yandex-cloud/yandex >= 0.264.0, < 1.0`, настроенный вызывающим root.

| Input | Тип | Назначение |
|---|---|---|
| `network_name`, `subnet_name` | `string` | Имена создаваемых ресурсов |
| `zone`, `subnet_cidr` | `string` | Зона и канонический IPv4 CIDR |
| `labels` | `map(string)` | Общие метки, по умолчанию `{}` |

Outputs — `network_id`, `subnet_id`, `route_table_id`, `gateway_id`.

```hcl
module "network" {
  source       = "../../modules/network"
  network_name = "kubesentinel-vpc"
  subnet_name  = "kubesentinel-subnet"
  zone         = "ru-central1-d"
  subnet_cidr  = "10.100.10.0/24"
}
```

Модуль рассчитан на одну подсеть с DNS по умолчанию. Адреса исходящего пула gateway могут меняться. Ограничение входящих соединений задают Security Groups на сетевых интерфейсах. [Маршрутизация](https://yandex.cloud/ru/docs/vpc/concepts/routing) · [NAT Gateway](https://yandex.cloud/ru/docs/vpc/concepts/gateways)
