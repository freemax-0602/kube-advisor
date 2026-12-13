# Архитектура Pilot

## Три среды

**Рабочая станция MacBook** запускает Terraform, хранит локальный State и подключается к VM по SSH. **Yandex Cloud** предоставляет Compute и VPC. **Локальный сервер с WSL2** предназначен для FastAPI, Web UI, Snapshot Worker, Audit Worker, RAG и LLM. Эти три среды выполняют разные роли даже в случае, когда MacBook и сервер выходят в интернет с общего домашнего адреса.

На схеме сплошные стрелки показывают соединения, для которых Terraform готовит сетевую инфраструктуру. Пунктиром обозначен будущий VPN. Подписи Kubernetes и инфраструктурных сервисов обозначают роли машин после настройки Ansible.

```mermaid
flowchart LR
    mac["MacBook администратора"]
    wsl["Локальный сервер WSL2"]
    internet["Интернет"]
    subgraph yc["Yandex Cloud · kubesentinel-vpc"]
        ip["Статический публичный IPv4"]
        nat["NAT Gateway"]
        subgraph subnet["kubesentinel-subnet · 10.100.10.0/24"]
            infra["infra-01 · 10.100.10.20"]
            cp["k8s-control-01 · 10.100.10.10"]
            worker["k8s-worker-01 · 10.100.10.11"]
        end
    end
    mac -->|"TCP 22 при bootstrap"| ip
    wsl -.->|"WireGuard UDP 51820"| ip
    ip -->|"публичный адрес интерфейса"| infra
    infra -->|"ProxyJump TCP 22"| cp
    infra -->|"ProxyJump TCP 22"| worker
    cp -->|"маршрут по умолчанию"| nat
    worker -->|"маршрут по умолчанию"| nat
    nat --> internet
```

### Вычислительные ресурсы

| Hostname | Роль | vCPU | RAM | Boot SSD | Адрес сетевого интерфейса |
|---|---|---:|---:|---:|---|
| `k8s-control-01` | Kubernetes Control Plane | 2 | 4 ГБ | 40 ГБ | `10.100.10.10` |
| `k8s-worker-01` | Kubernetes Worker | 4 | 8 ГБ | 60 ГБ | `10.100.10.11` |
| `infra-01` | Jump host, целевой хост PostgreSQL/pgvector и RabbitMQ, будущий WireGuard | 2 | 4 ГБ | 40 ГБ | `10.100.10.20` и статический внешний IPv4 |

Все VM используют `standard-v3`, `core_fraction = 100`, `network-ssd`, `preemptible = false` и зону `ru-central1-d` по умолчанию. Образ задаёт оператор через фиксированный `image_id`. Для всего окружения требуются 8 vCPU, 16 ГБ RAM и 140 ГБ SSD. Один Control Plane и одна зона задают границу отказоустойчивости пилота. Вынос базы и очереди на отдельную VM позволяет сохранить их при отказе исследуемого Worker. Отказ самой `infra-01` затронет хранение данных, очередь и административный доступ. [Профили VM](../infra/terraform/locals.tf)

### Адресный план

| Сеть | Стандартный диапазон | Кто настраивает |
|---|---|---|
| VM | `10.100.10.0/24` | Terraform создаёт VPC Subnet. Адреса узлов вычисляются как `cidrhost(subnet, offset)` со смещениями 10, 11 и 20. |
| WireGuard | `10.200.20.0/24` | Будущая конфигурация туннеля и пиров |
| Kubernetes Pods | `10.244.0.0/16` | Будущая конфигурация kubeadm и Calico |
| Kubernetes Services | `10.96.0.0/16` | Будущая конфигурация kubeadm |

Root проверяет попарную непересекаемость диапазонов. Например, первоначальный Service CIDR `10.96.0.0/12` включает адрес `10.100.10.10`; такой ввод отклоняется. Из четырёх диапазонов Terraform создаёт физическую облачную подсеть только для VM. Маршруты рабочей станции и домашнего VPN оператор проверяет отдельно. [Валидация адресации](../infra/terraform/variables.tf)

Для приватных узлов таблица маршрутов подсети направляет `0.0.0.0/0` на NAT Gateway. Адреса выхода этого gateway определяет облако. Для `infra-01` с собственным публичным IPv4 Yandex Cloud использует публичный адрес её интерфейса. Отсюда два различных пути — скачивание пакетов с Worker через gateway и вход администратора на `infra-01` через статический IPv4. [NAT Gateway в Yandex Cloud](https://yandex.cloud/ru/docs/vpc/concepts/gateways)

## Целевые потоки приложения

После установки Kubernetes, сервисов и ПО на WSL2 проект предусматривает следующие взаимодействия:

1. Collector читает Kubernetes API. Снимок передаётся в RabbitMQ на `infra-01`; Snapshot Worker на WSL2 получает его и сохраняет в PostgreSQL.
2. Запрос из Web UI поступает в FastAPI и далее через RabbitMQ в Audit Worker. Worker собирает данные снимка, добавляет контекст RAG, вызывает LLM и сохраняет результат для выдачи через UI.
3. Локальный RAG Pipeline разбивает документацию на фрагменты, вычисляет embeddings и хранит их в PostgreSQL с pgvector. Обучение и inference рассчитаны на локальную RTX 3060 с 12 ГБ VRAM.

Эти потоки объясняют, почему узлам Kubernetes нужен доступ к AMQPS, а локальному серверу нужен VPN-доступ к очереди и БД. Проверка `terraform test` охватывает инфраструктурные контракты до установки приложения. [Архитектура и потоки данных проекта](../Agents.md) · [Матрица портов](network-access.md)
