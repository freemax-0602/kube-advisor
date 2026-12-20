# Compute

Создаёт одну непрерываемую VM `yandex_compute_instance` с загрузочным диском и одним сетевым интерфейсом. Образ должен поддерживать cloud-init, Debian-совместимые пакеты и службу SSH с именем `ssh`. Pilot использует Debian 12 x86_64.

Требования — Terraform `>= 1.9, < 2.0` и Provider `yandex-cloud/yandex >= 0.264.0, < 1.0` от root.

| Input | Тип | Назначение |
|---|---|---|
| `name`, `hostname`, `zone`, `platform_id` | `string` | Идентичность и размещение VM |
| `resources` | `object` | Числа `cores`, `memory_gb`, `core_fraction` |
| `boot_disk` | `object` | Число `size_gb`, строки `type`, `image_id` |
| `subnet_id`, `private_ip` | `string` | Подсеть и закреплённый адрес интерфейса |
| `public_ip` | `object({ address = string })` | Зарезервированный в зоне адрес. По умолчанию `null`. |
| `security_group_ids` | `list(string)` | Минимум одна явно заданная группа |
| `admin_user`, `ssh_public_key` | `string` | Имя администратора Linux и строка публичного ключа OpenSSH |
| `labels` | `map(string)` | Метки, по умолчанию `{}` |

Outputs — `instance_id`, `hostname`, `fqdn`, `private_ip`, `public_ip`. Для приватных VM значение `public_ip` равно `null`.

```hcl
module "worker" {
  source             = "../../modules/compute"
  name               = "k8s-worker-01"
  hostname           = "k8s-worker-01"
  zone               = "ru-central1-d"
  platform_id        = "standard-v3"
  resources          = { cores = 4, memory_gb = 8, core_fraction = 100 }
  boot_disk          = { size_gb = 60, type = "network-ssd", image_id = var.image_id }
  subnet_id          = module.network.subnet_id
  private_ip         = "10.100.10.11"
  security_group_ids = [module.security.security_group_ids["worker"]]
  admin_user         = "ansible"
  ssh_public_key     = var.ssh_public_key
}
```

При первом запуске шаблон `templates/cloud-init.yaml.tftpl` задаёт hostname, создаёт администратора с `sudo`, устанавливает публичный ключ, блокирует пароль, запрещает удалённый root login и обеспечивает наличие `python3`. Перед reload конфигурация SSH проверяется через `sshd -t`. Для установки пакета нужен доступ к репозиториям. Последующее управление пользователями, службами и ротацией ключей следует выполнять средствами управления конфигурацией. Данные `user-data` доступны в metadata и Terraform State, поэтому передавайте только публичный ключ. [Схема Compute Instance](https://raw.githubusercontent.com/yandex-cloud/terraform-provider-yandex/v0.264.0/docs/resources/compute_instance.md) · [Cloud-init и metadata](https://yandex.cloud/ru/docs/compute/operations/vm-metadata/update-vm-metadata)
