# Security

Создаёт по одному `yandex_vpc_security_group` на роль. Аргумент `policies` задаёт входящие и исходящие TCP/UDP-правила. Каждый ключ правила служит его описанием. В Pilot доверенные внутренние адреса вычисляются до создания VM из той же карты, которая назначает адреса сетевым интерфейсам.

Требования — Terraform `>= 1.9, < 2.0` и Provider `yandex-cloud/yandex >= 0.264.0, < 1.0` от root.

| Input | Тип | Назначение |
|---|---|---|
| `network_id`, `name_prefix` | `string` | VPC и префикс имён групп |
| `policies` | `map(object)` | Для каждой роли две карты `ingress` и `egress`. У правила есть `protocol`, целочисленный `port`, список IPv4 `cidrs`. |
| `labels` | `map(string)` | Общие метки, по умолчанию `{}`. Метка `role` берётся из ключа карты. |

Output `security_group_ids` сопоставляет роли с ID групп. Пустая карта правил в одном направлении не разрешает новые соединения в этом направлении. Для соединения между двумя VM нужны разрешения на исходящей и принимающей стороне. Ответный трафик учитывается stateful-механизмом SG.

```hcl
module "security" {
  source      = "../../modules/security"
  network_id  = module.network.network_id
  name_prefix = "example"
  policies = {
    worker = {
      ingress = { jump-ssh = { protocol = "TCP", port = 22, cidrs = ["10.100.10.20/32"] } }
      egress  = { api = { protocol = "TCP", port = 6443, cidrs = ["10.100.10.10/32"] } }
    }
  }
}
```

Через VPC SG фильтруются пакеты, проходящие через облачный интерфейс. Доступ к сервисам за WireGuard на том же сервере нужно ограничить на `wg0` при настройке ОС. Полная матрица Pilot приведена в [README окружения](../../environments/pilot/README.md). [Группы безопасности Yandex Cloud](https://yandex.cloud/ru/docs/vpc/concepts/security-groups)
