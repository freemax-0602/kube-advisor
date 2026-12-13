# Правила сети и доступа

## Что указывать в SSH и WireGuard CIDR

В `trusted_ssh_cidr` укажите публичный IPv4 источника SSH к `infra-01` с маской `/32`. VPN и прямой выход через Wi-Fi могут давать разные внешние адреса даже на одном MacBook. Если SSH и WireGuard выходят через один и тот же домашний NAT, одинаковый `/32` допустим в обоих параметрах. Каждый из них управляет своим портом. [Как проверить путь SSH на macOS](operations.md#bootstrap-ssh-на-macos)

| Параметр | Кто и куда подключается | Когда действует |
|---|---|---|
| `trusted_ssh_cidr`, строка | Администратор → публичный IP `infra-01`, TCP 22 | Только при `bootstrap_ssh_enabled = true`. При включении нужен канонический IPv4 CIDR уже `/0`. |
| `wireguard_peer_cidrs`, множество строк | Внешние адреса пиров → публичный IP `infra-01`, UDP 51820 | При непустом списке появляется правило для handshake. Для работы туннеля понадобится WireGuard на обеих сторонах. |
| `address_plan.vpn`, строка | Адреса пиров внутри туннеля | По умолчанию `10.200.20.0/24`. Этот диапазон резервируется для этапа настройки VPN. |

Пример для одной домашней сети приведён с адресом документации. При заполнении `terraform.tfvars` замените его своим внешним IPv4.

```hcl
bootstrap_ssh_enabled = true
trusted_ssh_cidr      = "203.0.113.25/32"
wireguard_peer_cidrs  = ["203.0.113.25/32"]
```

Если WireGuard будет настроен позднее, можно начать с `wireguard_peer_cidrs = []`. Если рабочая станция и WSL2 находятся в разных сетях, включите в список внешние адреса тех сетей, откуда действительно будут приходить пакеты WireGuard. При смене адреса провайдером обновите соответствующий CIDR и проверьте план. [Входные переменные](../infra/terraform/variables.tf)

## Матрица разрешённых соединений

В таблице используются стандартные private IP. Стрелка показывает инициатора соединения. Между двумя облачными VM соответствующие разрешения задаются одновременно на egress источника и ingress назначения. SG учитывают состояние соединения для обратного трафика. [Политики Pilot](../infra/terraform/locals.tf) · [Security Groups Yandex Cloud](https://yandex.cloud/ru/docs/vpc/concepts/security-groups)

| Источник | Назначение | Протокол и порт | Для чего разрешён |
|---|---|---|---|
| `trusted_ssh_cidr` | `infra-01`, публичный адрес | TCP 22 | Временный bootstrap SSH |
| `wireguard_peer_cidrs` | `infra-01`, публичный адрес | UDP 51820 | Внешние пакеты WireGuard |
| `infra-01` (.20) | Control Plane (.10), Worker (.11) | TCP 22 | SSH ProxyJump, в том числе для Ansible |
| Control Plane, Worker, `infra-01` | Control Plane | TCP 6443 | Kubernetes API, включая административный доступ через `infra-01` |
| Control Plane | Control Plane, Worker | TCP 10250 | Kubelet API |
| Control Plane | Worker | UDP 4789 | Calico VXLAN |
| Worker | Control Plane | UDP 4789 | Calico VXLAN в обратном направлении |
| Control Plane, Worker | `infra-01` | TCP 5671 | Публикация Collector по AMQPS независимо от того, на каком из двух узлов размещён Pod |
| Все три VM | Резолвер подсети `10.100.10.2/32` | UDP и TCP 53 | DNS |
| Все три VM | `0.0.0.0/0` | TCP 80 и 443 | Исходящий доступ к пакетам и registry. Правило для TCP 80 также охватывает metadata `169.254.169.254`. |

Список разрешений VPC для PostgreSQL не содержит TCP 5432. После настройки VPN локальные workers будут обращаться к PostgreSQL и RabbitMQ на самом `infra-01`. На внешний интерфейс сервера поступает UDP 51820; расшифрованный TCP-трафик появляется на `wg0` уже внутри гостевой ОС. Поэтому в Ansible предстоит ограничить доступ к TCP 5432 и 5671 по VPN-адресам пиров, настроить bind-адреса сервисов, правила host firewall и TLS для AMQPS. Порты RabbitMQ Management публично закрыты.

Для трафика Collector к RabbitMQ SG ожидает адрес узла `/32`. При подготовке Calico нужно проверить исходящий SNAT для пакетов Pod, направленных к `infra-01`. Иначе источник пакета не совпадёт с правилом `collector-amqps`. [Требования Calico](https://docs.tigera.io/calico/latest/getting-started/kubernetes/requirements)

## Смена пути администратора

```mermaid
sequenceDiagram
    participant A as Администратор
    participant I as infra-01
    participant W as Worker
    A->>I: Bootstrap SSH на публичный IPv4
    I->>W: ProxyJump к 10.100.10.11 по TCP 22
    Note over A,I: Следующий этап — настройка WireGuard и маршрута к 10.100.10.20/32
    A->>I: Новый SSH-сеанс к 10.100.10.20 через VPN
    I->>W: Проверка ProxyJump по приватному пути
    Note over A,I: После успешной проверки владелец отключает bootstrap
```

Флаг `bootstrap_ssh_enabled = false` удаляет временное ingress-правило TCP 22 на `infra-01`. В Root outputs при этом `jump_host` становится равен приватному адресу `10.100.10.20`. Статический публичный адрес по-прежнему нужен как endpoint WireGuard. Работоспособность нового пути стоит проверить в отдельном SSH-сеансе до применения изменения. [Выбор jump host в коде](../infra/terraform/outputs.tf) · [Команды проверки](operations.md)
