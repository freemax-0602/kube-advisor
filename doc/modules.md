# Terraform-модули и манифест cloud-init

## Как читать конфигурацию

Начните с `main.tf` в `infra/terraform`. Он связывает три модуля и резервирует один публичный адрес. Схема показывает, кто предоставляет данные следующему компоненту. Стрелка от Provider опущена для читаемости — его конфигурацию из Root наследуют все модули.

```mermaid
flowchart TD
    config["Переменные оператора и locals"]
    vpc["network · VPC"]
    gateway["network · NAT Gateway"]
    routes["network · Route Table"]
    subnet["network · Subnet"]
    rules["security · три группы по ролям"]
    address["Root · статический IPv4"]
    machines["compute · по одному экземпляру на hostname"]
    inventory["Root outputs · hosts, groups, jump_host, network"]
    vpc --> routes
    gateway --> routes
    routes --> subnet
    vpc --> subnet
    vpc --> rules
    config --> rules
    config --> machines
    subnet --> machines
    rules --> machines
    address -->|"только infra-01"| machines
    machines --> inventory
    subnet --> inventory
```

Адрес каждого узла известен до создания VM. В `locals.tf` из тех же адресов формируются CIDR `/32` для политик. Поэтому Security Groups можно создать раньше VM, а Terraform сможет назначить готовый SG ID при создании интерфейса.

| Файл Root | Назначение |
|---|---|
| [main.tf](../infra/terraform/main.tf) | Вызовы модулей, `for_each` по hostname, ресурс `yandex_vpc_address.infra` |
| [locals.tf](../infra/terraform/locals.tf) | Профили машин, адреса, labels и политики по ролям |
| [variables.tf](../infra/terraform/variables.tf) | Значения по умолчанию, типы и проверки входов |
| [providers.tf](../infra/terraform/providers.tf), [versions.tf](../infra/terraform/versions.tf) | Целевое облако, каталог, зона, Terraform `~> 1.17.0` и Provider `yandex-cloud/yandex = 0.264.0` |
| [lock-файл](../infra/terraform/.terraform.lock.hcl) | Выбранная версия Provider и контрольные суммы пакетов |
| [backend.tf](../infra/terraform/backend.tf) | Путь к local State и каталог именованных workspaces |
| [outputs.tf](../infra/terraform/outputs.tf) | Данные хостов, адрес jump host, группы Ansible и ID сети |

Root разворачивает **11 ресурсов Terraform**. Четыре принадлежат Network Module, три — Security Module, три VM — экземплярам Compute Module, один внешний адрес — самому Root. Загрузочные диски описаны вложенным блоком VM. Имя узла образует стабильный адрес, например `module.compute["k8s-worker-01"].yandex_compute_instance.this`. Поэтому переименование ключа узла требует проверки плана на замену.

## Network Module

| Ресурс в модуле | Что получает | Что предоставляет |
|---|---|---|
| `yandex_vpc_network.this` | Имя сети и labels | VPC ID для подсети, таблицы и SG |
| `yandex_vpc_gateway.egress` | Имя и блок `shared_egress_gateway {}` | ID gateway для default route |
| `yandex_vpc_route_table.egress` | Network ID и Gateway ID | Таблицу со статическим маршрутом `0.0.0.0/0` |
| `yandex_vpc_subnet.this` | Network ID, Route Table ID, зону и IPv4 CIDR | Subnet ID для сетевых интерфейсов |

Входы — `network_name`, `subnet_name`, `zone`, `subnet_cidr` и необязательная карта `labels`. Выходы — `network_id`, `subnet_id`, `gateway_id`, `route_table_id`. Валидация модуля принимает каноническую частную IPv4-подсеть RFC 1918 с маской от `/16` до `/28`. Для самого Pilot верхняя граница длины префикса — `/27`, чтобы адрес со смещением 20 поместился в подсеть. [Реализация](../infra/terraform/modules/network/main.tf) · [Валидация](../infra/terraform/modules/network/variables.tf)

## Security Module

Вход `policies` — карта по ключам ролей. Каждая роль имеет две карты, `ingress` и `egress`. Ключ отдельного правила используется как его описание. Например, в политике Worker правило `jump-ssh` содержит протокол `TCP`, порт `22` и один CIDR `10.100.10.20/32`. При подключении по ProxyJump исходящее соединение к Worker открывает `infra-01`.

Модуль получает также `network_id`, `name_prefix` и необязательные `labels`. Через `for_each` создаётся по одному `yandex_vpc_security_group.role` на роль. Вложенные `dynamic`-блоки переносят правила в SG. Валидация проверяет протокол TCP/UDP, целый порт 1–65535 и непустой список IPv4 CIDR. Выход `security_group_ids` — карта `роль → SG ID`; например, Root передаёт `security_group_ids["worker"]` в сетевой интерфейс Worker. [Реализация](../infra/terraform/modules/security/main.tf) · [Фактические правила Pilot](network-access.md)

## Compute Module

Каждый вызов создаёт одну `yandex_compute_instance.this`. Количество машин и их роли определяет вызывающий Root. Общие labels — `project=kubesentinel`, `environment=pilot`; VM получают также `role`.

| Вход | Использование |
|---|---|
| `name`, `hostname`, `zone`, `platform_id` | Имя ресурса, имя гостевой ОС, зона и платформа Compute |
| `resources` | Объект с `cores`, `memory_gb`, `core_fraction` |
| `boot_disk` | Объект с `size_gb`, `type` и закреплённым `image_id` |
| `subnet_id`, `private_ip`, `security_group_ids` | Подсеть, заданный IPv4 и минимум одна явная SG для интерфейса |
| `public_ip` | По умолчанию `null`, тогда `nat = false`. Для `infra-01` Root передаёт объект с зарезервированным `address`, и этот адрес попадает в `nat_ip_address`. |
| `admin_user`, `ssh_public_key` | Входы шаблона cloud-init. Имя должно соответствовать проверке Linux username, ключ передаётся в формате OpenSSH. |
| `labels` | Метки VM, по умолчанию пустая карта |

Модуль возвращает `instance_id`, `hostname`, `fqdn`, `private_ip`, `public_ip`. У приватной VM последний выход равен `null`. Root собирает эти значения в инвентарь. Получить его после развёртывания можно командой `terraform output -json hosts`. [Реализация](../infra/terraform/modules/compute/main.tf) · [Контракт выходов](../infra/terraform/modules/compute/outputs.tf)

## Что выполняет cloud-init

Terraform вызывает `templatefile` для каждой VM и передаёт в шаблон `hostname`, `admin_user` и `ssh_public_key`. Функция `yamlencode` сериализует значения в YAML. Результат поступает в `metadata["user-data"]`. На первом запуске Debian обработает его следующим образом.

1. Установит hostname и создаст администратора с оболочкой `/bin/bash`, членством в `sudo` и `NOPASSWD:ALL`. Владение приватной половиной этого SSH-ключа даёт полный административный доступ.
2. Поместит публичный ключ в `ssh_authorized_keys`, заблокирует пароль пользователя и отключит парольную SSH-аутентификацию.
3. Запишет `/etc/ssh/sshd_config.d/00-kubesentinel.conf` с владельцем `root:root` и правами `0644`. Директивы задают `PermitRootLogin no`, `PasswordAuthentication no` и `KbdInteractiveAuthentication no`.
4. Обеспечит наличие пакета `python3` для последующего Ansible. Команда из `runcmd` проверит синтаксис через `/usr/sbin/sshd -t` и при успехе выполнит `systemctl reload ssh`.

Признак успешного создания VM в Terraform сам по себе не подтверждает завершение cloud-init. На машине это проверяет `cloud-init status --wait`; для SSH следует проверить действующие параметры через `sudo sshd -T`. Пользователи и службы после первого запуска переходят в ведение Ansible. В шаблон можно передавать только публичный ключ, поскольку `user-data` сохраняется в metadata и State. [Шаблон cloud-init](../infra/terraform/modules/compute/templates/cloud-init.yaml.tftpl)
