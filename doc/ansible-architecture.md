# Архитектура Ansible для Kubernetes Pilot

Ansible превращает две уже созданные Debian VM в кластер Kubernetes 1.31.14. Граница между созданием машин и настройкой ОС проходит по Terraform Outputs и SSH: Terraform публикует адреса и роли, cloud-init готовит административного пользователя и Python, а Ansible проверяет узлы и выполняет bootstrap. Оператор запускает playbooks с рабочей станции из `infra/ansible`. [Инструкция первого запуска и приёмки](kubernetes-pilot.md)

## Где выполняются операции

```mermaid
flowchart LR
    TF["Terraform Outputs"] -->|сохранённый JSON| GEN["generate_inventory.py"]
    GEN --> INV["inventory/pilot/hosts.yml"]
    INV --> A["Ansible на рабочей станции"]
    A -->|SSH| J["infra-01 · bastion"]
    J -->|TCP 22| CP["k8s-control-01 · 10.100.10.10"]
    J -->|TCP 22| W["k8s-worker-01 · 10.100.10.11"]
    W -->|Kubernetes API · TCP 6443| CP
    CP -->|Kubelet API · TCP 10250| W
    CP <-->|Calico VXLAN · UDP 4789| W
```

На рабочей станции находятся SSH identity, доверенные host keys, inventory и шаблоны. ProxyJump передаёт SSH-соединение через `infra-01`; аутентификация конечного узла выполняется клиентом на рабочей станции. На Control Plane выполняются административные запросы к API через `/etc/kubernetes/admin.conf`. Во время join роль worker делегирует выпуск token на Control Plane, а команду `kubeadm join` выполняет на worker. В обратном направлении роль проверки делегирует чтение VXLAN-интерфейса тому узлу, которому он принадлежит. На bastion роли не назначаются. [Сетевая политика Pilot](network-access.md)

## Как конфигурация попадает на узел

| Источник | Контракт и потребитель |
|---|---|
| Terraform `hosts.value`, `groups.value`, `jump_host.value` | Генератор проверяет состав Pilot, соответствие ролей хостам, адреса и SSH user. Из проверенных полей собирает ProxyJump с портом 22. Успешная генерация атомарно заменяет локальный inventory. |
| `inventory/pilot/hosts.yml` | Группы Terraform `control_plane`, `worker` и `infra` отображаются в `control_plane`, `workers` и `infrastructure`. Родительская группа `kubernetes` объединяет первые две. |
| `inventory/pilot/group_vars/` | Общие SSH-параметры действуют на уровне inventory. Для группы `kubernetes` задаются сети, версии, CRI socket и DNS domain. API endpoint вычисляется из приватного адреса единственного Control Plane. |
| `roles/<role>/defaults/main.yml` | Роль задаёт свои значения по умолчанию, например пороги preflight, время жизни token или интервалы ожидания. Параметры конкретного Pilot можно переопределить через group vars. |
| Facts и ответы API | Preflight получает IP, MTU и интерфейс непосредственно с узла. Проверки существующего кластера используют текущую регистрацию Node и ConfigMap kubeadm. Эти данные определяют, можно ли безопасно продолжать. |

После пересоздания VM или смены jump-адреса оператор обновляет экспорт и inventory и сверяет host keys. Адреса подсетей задаются отдельно: выход `network` содержит идентификаторы ресурсов, поэтому подмена адресации в inventory не изменит VPC. [Terraform Outputs](../infra/terraform/outputs.tf) · [Генератор](../infra/ansible/scripts/generate_inventory.py) · [Переменные кластера](../infra/ansible/inventory/pilot/group_vars/kubernetes.yml)

## Как связаны восемь ролей

| Этап | Где | Что получает следующий этап |
|---|---|---|
| 1. [preflight](../infra/ansible/roles/preflight/README.md) | Оба узла | Проверенные Debian 12/amd64, SSH, sudo, ресурсы, время, DNS, репозитории, маршруты и уникальные идентификаторы. Факт `preflight_node` содержит MTU и результат осмотра kubeadm. |
| 2. [common](../infra/ansible/roles/common/README.md) | Оба узла | Приватное разрешение имён, отключённый swap, рабочие и сохраняемые после перезагрузки модули ядра и sysctl. Отдельно проверяются постоянные swap units и фактически активный swap. |
| 3. [containerd](../infra/ansible/roles/containerd/README.md) | Оба узла | containerd 1.7.29 с CRI v1, overlayfs и systemd cgroups. Конфигурацией управляет шаблон TOML v2. Изменение шаблона вызывает handler перезапуска. |
| 4. [kubernetes_packages](../infra/ansible/roles/kubernetes_packages/README.md) | Оба узла | kubeadm, kubelet и kubectl версии 1.31.14 из репозитория с отдельным APT keyring. Роль удерживает версии пакетов и проверяет RuntimeReady через CRI socket. |
| 5. [control_plane](../infra/ansible/roles/control_plane/README.md) | Control Plane | Приватный API, локальный stacked etcd, root-only kubeconfig и работающие static Pods. Готовность worker здесь ещё не требуется. |
| 6. [calico](../infra/ansible/roles/calico/README.md) | Control Plane → API | Зарегистрированные CRD, DaemonSet calico-node и контроллеры. Перед применением workloads роль сверяет уже существующие IPPool. |
| 7. [worker](../infra/ansible/roles/worker/README.md) | Worker с делегированием на Control Plane | Зарегистрированный Ready-узел с ожидаемым именем, приватным IP и CRI socket. |
| 8. [cluster_verify](../infra/ansible/roles/cluster_verify/README.md) | Control Plane и чтение интерфейсов на обоих узлах | Сверены топология Node, taint, версии, API, etcd, системные Pods, CIDR и параметры туннелей. |

Основной playbook использует последовательные plays. Сбой одного узла останавливает зависимые этапы. Standalone `preflight.yml` проверяет готовность к изменениям, а `verify.yml` подходит для диагностики работающего кластера. Теги позволяют повторить выбранную роль при выполненных зависимостях. [Оркестрация](../infra/ansible/playbooks/kubernetes.yml) · [Зависимости тегов](../infra/ansible/README.md)

## Bootstrap, доверие и повторный запуск

**Чистые узлы.** Control Plane получает четыре документа kubeadm: InitConfiguration с локальным endpoint, ClusterConfiguration с версией и сетями, KubeletConfiguration с systemd cgroups и KubeProxyConfiguration с режимом iptables. Перед init проверяются конфигурация и доступность образов. Стандартный taint сохраняет Control Plane для системных компонентов. Один экземпляр etcd на этом узле определяет границу отказоустойчивости Pilot. [Шаблон kubeadm](../infra/ansible/roles/control_plane/templates/kubeadm-init.yaml.j2)

**Присоединение worker.** Control Plane выдаёт token с TTL 15 минут и вычисляет SHA-256 открытого ключа CA для проверки подлинности API. На worker временный файл в `/run` имеет права `0600`. Чувствительные операции используют `no_log`. При штатном завершении блока, в том числе после ошибки join, секция `always` предусматривает удаление файла и отзыв token. При обрыве связи дополнительным ограничением остаётся TTL. [Логика join](../infra/ansible/roles/worker/tasks/main.yml)

**Существующий кластер.** Для повторного запуска preflight сопоставляет локальные файлы и маркеры принадлежности с ответом приватного API. На зарегистрированном узле запрос с kubelet.conf должен вернуть тот же Node UID, что и запрос от администратора. Проверяются machine-id, InternalIP, версия kubelet, endpoint и адресный план kubeadm. При согласованном состоянии роли пропускают init, join и выдачу token. Частичная PKI, оставшиеся данные etcd или несовпадающая регистрация требуют диагностики владельца. [Осмотр локального состояния](../infra/ansible/roles/preflight/files/inspect_node.py) · [Сверка с API](../infra/ansible/roles/preflight/tasks/existing.yml)

## Как работает сеть Pods

Узлы находятся в одной подсети `10.100.10.0/24`. Pod CIDR `10.244.0.0/16` используется одновременно kubeadm и Calico IPPool. Service CIDR `10.96.0.0/16` оставляет адреса VM за пределами пространства ClusterIP. Диапазон `10.200.20.0/24` зарезервирован для VPN. Явный `node-ip` kubelet и выбор Calico по Kubernetes InternalIP привязывают туннель к приватному адресу узла.

Роль скачивает официальный VXLAN-манифест Calico v3.29.7, проверяет SHA-256 и применяет Kustomize overlay. В базовом манифесте стоит `CrossSubnet`. Pilot задаёт `Always`, чтобы трафик между Pods на разных VM проходил через VXLAN даже при общей подсети VM. IP-in-IP отключён. MTU туннеля по умолчанию равен меньшему MTU приватных интерфейсов за вычетом 50 байт; для пути с меньшим измеренным MTU предусмотрен `calico_underlay_mtu`. Для каждого набора объектов роль выполняет server-side diff. Изменения применяются с field manager `kubesentinel-calico` после выявления отличий. [Overlay Pilot](../infra/ansible/roles/calico/templates/kustomization.yaml.j2) · [Применение объектов](../infra/ansible/roles/calico/tasks/reconcile.yml)

## Как подтвердить результат

| Уровень | Что устанавливает проверка |
|---|---|
| Локальные тесты | Синтетические Outputs проверяют генератор и защиту от ошибочного ввода. Тесты preflight покрывают частичную PKI, конфликт CIDR, swap и чужой runtime. Рендер на localhost и kubectl kustomize позволяют проверить итоговые конфигурации до обращения к стенду. |
| `verify.yml` | Готовность Node и rollout Calico проверяются отдельно от существования устройства. Роль ждёт rollout, сверяет IPPool, затем ожидает `vxlan.calico` и проверяет его MTU, UDP-порт 4789 и локальный адрес на каждой VM. |
| `smoke.yml` | В уникальном Namespace один клиент временно размещается на Control Plane с toleration, а сервер на worker. Проверяются прямой Pod IP между узлами, ClusterIP, CoreDNS, внешний HTTPS, запрещённый и разрешённый запросы после NetworkPolicy. При очистке используется UID созданного Namespace. |
| Повтор основного playbook | Оператор сверяет recap, пропуск init/join, идентичность Node и стабильность runtime. Этот прогон проверяет повторяемость установки на уже работающем стенде. |

Владелец Pilot подтвердил успешные `verify.yml`, smoke-тест, проверку идемпотентности и последующий ручной осмотр с Control Plane. Это результат приёмки существующего стенда. Для нового окружения порядок приёмки следует повторить. Выбранная для исследования ветка Kubernetes 1.31 завершила поддержку 11 ноября 2025 года. [Руководство оператора](kubernetes-pilot.md) · [Состояние ветки Kubernetes 1.31](https://kubernetes.io/releases/1.31/)
