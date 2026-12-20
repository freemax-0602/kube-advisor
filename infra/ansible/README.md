# Kubernetes Pilot через Ansible

Схема узлов, контракты ролей и проверки состояния при повторном запуске собраны в [архитектуре Ansible](../../doc/ansible-architecture.md).

Для первого развёртывания используйте пошаговое руководство. Оно включает проверку ключей SSH обоих участков, признаки готовности и диагностику прерванной установки. [Запуск и приёмка Pilot](../../doc/kubernetes-pilot.md)

Два узла Debian 12 amd64 образуют один kubeadm-кластер. Control Plane использует локальный stacked etcd. Обычные Pods планируются на worker. Хост `infra-01` передаёт SSH-трафик и находится вне групп, к которым применяются роли. Публичный Kubernetes API, HA и хранение admin.conf на контроллере в эту схему не входят.

```text
terraform output -json → generate_inventory.py → inventory/pilot/hosts.yml
Ansible → SSH bastion (infra-01) ┬→ k8s-control-01 10.100.10.10
                                └→ k8s-worker-01  10.100.10.11
             Private API :6443 · kubelet :10250 · VXLAN UDP :4789
```

## Версии и адресация

| Компонент | Версия Pilot | Совместимость |
|---|---|---|
| Ansible controller | ansible-core 2.22.1, Python 3.13–3.15 | Встроенные модули Ansible. Debian 12 target обычно использует Python 3.11. [Матрица Ansible](https://docs.ansible.com/projects/ansible/latest/reference_appendices/release_and_maintenance.html) |
| kubeadm, kubelet, kubectl | v1.31.14, пакеты 1.31.14-1.1 | Последний patch серии, CRI v1, kubeadm v1beta4, kube-proxy iptables. Ветка вышла из поддержки 11 ноября 2025 года. [Kubernetes 1.31](https://kubernetes.io/releases/1.31/) · [APT](https://pkgs.k8s.io/core:/stable:/v1.31/deb/) |
| Runtime | containerd 1.7.29, containerd.io 1.7.29-1~debian.12~bookworm | Пакет из APT Docker, TOML v2, systemd cgroups, pause:3.10. Docker Engine в набор пакетов не входит. [Матрица runtime](https://github.com/containerd/containerd/blob/v2.0.4/RELEASES.md#kubernetes-support) · [Конфигурация CRI](https://kubernetes.io/docs/setup/production-environment/container-runtimes/) |
| Calico | v3.29.7 | Релизный VXLAN-манифест и минимальный Kustomize patch. В матрице 3.29 есть Kubernetes 1.31. [Матрица Tigera](https://github.com/tigera/docs/blob/5315dba3daa1e519076c61c6d90d192cee5ef38a/calico_versioned_docs/version-3.29/_includes/partials/_system-requirements.mdx#L176-L182) · [Исходный манифест](https://github.com/projectcalico/calico/blob/v3.29.7/manifests/calico-vxlan.yaml) |
| Диагностика | cri-tools 1.31.1-1.1, kubernetes-cni 1.5.1-1.1 | Устанавливаются из подписанного репозитория Kubernetes. |
| Smoke | busybox:1.36.1, curlimages/curl:8.12.1 | Временные непривилегированные Pods. |

Адресный план определён в `inventory/pilot/group_vars/kubernetes.yml`. VM используют `10.100.10.0/24`, VPN зарезервирован в `10.200.20.0/24`, Pods получают `10.244.0.0/16`, Services — **`10.96.0.0/16`**. Диапазон `10.96.0.0/12` включает подсеть VM, и preflight отклонит его. Домен DNS — `cluster.local`.

## Подготовка контроллера и inventory

Следующие команды выполняет владелец с рабочей станции. Начните из корня репозитория. Нужны OpenSSH, Python с venv, чтение Outputs рабочего Terraform root и SSH-ключ в локальном агенте или стандартном OpenSSH identity file. Общая переменная `ansible_user` приходит из Terraform для каждого узла.

```sh
cd infra/ansible
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-controller.txt
umask 077
terraform -chdir=../terraform output -json > terraform-output.json
python scripts/generate_inventory.py terraform-output.json inventory/pilot/hosts.yml
ansible-inventory --graph
```

Можно начать с ранее сохранённого JSON. Генератор читает только переданный файл, формирует аргументы SSH из проверенных полей и атомарно записывает inventory с правами 0600. Реальные inventory и экспорт игнорируются Git. В `tests/fixtures/` и `hosts.yml.example` находятся учебные адреса. После смены IP bastion, пользователя или bootstrap-режима обновите экспорт. Приватный jump-адрес требует уже работающего маршрута с рабочей станции.

### Доверие SSH

Сверьте ED25519 fingerprints **трёх** машин через доверенный канал, например консоль каждой VM и команду `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`. По проверенным публичным host keys подготовьте записи OpenSSH known_hosts для действующего адреса bastion и двух приватных IP. Если есть только проверенные fingerprints, при первом ручном подключении используйте `StrictHostKeyChecking=ask` и сравните показанный fingerprint до подтверждения. Для приватных IP первый вход проходит через уже проверенный bastion. Пересозданная VM требует новой сверки.

ProxyJump запускает отдельный SSH-процесс для bastion. В локальной конфигурации OpenSSH для **активного адреса bastion** задайте `Port 22`, `StrictHostKeyChecking yes` и, при необходимости, `IdentityFile`. Убедитесь через `ssh -G <jump-ip>`, что применились нужные параметры. Для целевых VM включены host key checking, явный порт и BatchMode. Если macOS направляет адрес через `utun`, используйте проверенный маршрут из инструкции проекта для bastion. Конфигурация Ansible не привязывает все машины к локальному интерфейсу `en0`. [Диагностика SSH и маршрута](../../doc/operations.md)

## Ручное развёртывание и проверка

Из `infra/ansible` с активированным venv и сгенерированным inventory:

```sh
ansible-playbook playbooks/preflight.yml
ansible-playbook playbooks/kubernetes.yml
ansible-playbook playbooks/verify.yml
```

Первый запуск preflight читает состояние узлов. Основной playbook повторяет preflight перед изменениями. Сбой на одном узле останавливает зависимые этапы. Во время установки kubelet может ожидать kubeadm-конфигурацию, а CoreDNS — CNI и worker. На последнем этапе обе Node и системные компоненты должны быть Ready. Для ручной диагностики на Control Plane используйте `sudo kubectl --kubeconfig=/etc/kubernetes/admin.conf get nodes -o wide` и `sudo kubectl --kubeconfig=/etc/kubernetes/admin.conf get --raw='/readyz?verbose'`. Admin kubeconfig содержит закрытый ключ и остаётся у root на Control Plane.

| Тег | Группа | Зависимость / результат |
|---|---|---|
| preflight | kubernetes | Проверяет оба узла перед любым этапом основного playbook. Для полной проверки используйте обе машины. |
| common | kubernetes | Настраивает Linux, swap, модули, sysctl и имена узлов. |
| containerd | kubernetes | Требует common. Запускает CRI с systemd cgroups. |
| kubernetes_packages | kubernetes | Требует containerd. Проверяет версии и RuntimeReady. |
| control_plane | control_plane | Требует пакеты и runtime. Поднимает приватный API. |
| calico | control_plane | Требует работающий API, kubectl и результаты preflight обоих узлов. |
| worker | workers | Требует API, CRI и установленные ресурсы Calico. |
| verify | control_plane с чтением интерфейсов обоих узлов | Требует завершённый join. |
| smoke_test | control_plane | Только отдельный playbook и явное согласие. |

Пример повторения одного этапа — `ansible-playbook playbooks/kubernetes.yml --tags calico`. После исправления сетевой ошибки обычно достаточно повторить основной playbook целиком. Изменение CIDR, версии существующего кластера, сертификатов и миграция чужой установки требуют отдельной процедуры.

### Проверка идемпотентности

Сохраните результаты первого `verify`, Node UID, время старта containerd и публичный fingerprint CA. На Control Plane Node UID доступны через `sudo kubectl --kubeconfig=/etc/kubernetes/admin.conf get nodes -o custom-columns=NAME:.metadata.name,UID:.metadata.uid`. На каждой VM время старта даёт `systemctl show containerd -p ActiveEnterTimestamp`. Для CA используйте `openssl x509 -in /etc/kubernetes/pki/ca.crt -noout -fingerprint -sha256`.

Повторите `ansible-playbook playbooks/kubernetes.yml` и `ansible-playbook playbooks/verify.yml`. На неизменившемся стенде сразу после первой установки ожидается `changed=0`. Сверьте Node UID, fingerprint и время старта. Задачи init, join и выдачи token должны быть пропущены. По истечении срока APT cache возможна отдельная актуализация метаданных. Репетиция через `--check` не подтверждает работу kubeadm или CNI.

### Smoke по разрешению владельца

```sh
ansible-playbook playbooks/smoke.yml -e smoke_approved=true
```

Playbook проверяет кластер и создаёт уникальный Namespace. Сервер и локальный клиент планируются на worker. Временный межузловой клиент получает nodeSelector и toleration для Control Plane. Проверяются прямой Pod IP, DNS, ClusterIP, внешний HTTPS и NetworkPolicy с запрещённым и разрешённым источником. Очистка использует UID созданного Namespace. Если контроллер аварийно завершился, проверьте оставшийся Namespace и его UID/метку перед ручной очисткой.

## Структура и параметры

`scripts/` содержит офлайн-генератор, `inventory/pilot/` — входные параметры, `playbooks/` — четыре точки запуска, `roles/` — восемь ролей, `tests/` — синтетический экспорт, unit-тесты, локальный рендер и манифесты smoke. README каждой роли описывает переменные, зависимости и условия завершения.

| Параметры | Назначение |
|---|---|
| `private_ip`, `ansible_host`, `ansible_user`, `ansible_port` | Значения по хостам в inventory. Приватный адрес участвует в выборе InternalIP. |
| `pilot_subnet`, `pilot_vpn`, `pod_subnet`, `service_subnet`, `cluster_domain` | Сети и DNS, сверяемые с kubeadm, маршрутами и IPPool. |
| `control_host`, `control_ip`, `api_endpoint`, `admin_kubectl` | Вычислены из inventory. Административные запросы используют явный endpoint и kubeconfig. |
| `kubernetes_version`, `kubernetes_deb_version`, `containerd_version`, `containerd_deb_version` | Версии выбранной матрицы. Смена матрицы требует отдельного тестирования. |
| `cri_socket`, `sandbox_image` | CRI endpoint и sandbox image, общие для runtime и kubeadm. |
| `pilot_config_dir` | По умолчанию `/etc/kubesentinel`, рабочая директория root и маркеры принадлежности установки. |
| `calico_underlay_mtu` | По умолчанию меньший MTU приватных интерфейсов. Если измеренный path MTU меньше, задайте его до развёртывания. Overlay MTU равен underlay минус 50. |
| `worker_token_ttl`, `control_plane_extra_sans` | Время жизни join token и дополнительные имена API для первоначального сертификата. |
| `preflight_min_disk_gib`, `preflight_min_memory_mib`, `preflight_min_kernel` | Порог свободного места, доступной памяти и версии ядра. |
| `smoke_approved`, `smoke_external_url` | Явный допуск к smoke и HTTPS-адрес для проверки egress. |

## Локальная валидация без VM

```sh
work=$(mktemp -d)
python scripts/generate_inventory.py tests/fixtures/terraform-output.json "$work/hosts.yml"
python -m unittest discover -s tests -v
ansible-inventory -i "$work/hosts.yml" --list
ansible-inventory -i "$work/hosts.yml" --graph
(set -e; for play in playbooks/*.yml; do ansible-playbook -i "$work/hosts.yml" --syntax-check "$play"; done)
ansible-playbook -i "$work/hosts.yml" -i localhost, tests/render.yml --limit localhost -e "render_dir=$work"
```

Для полного теста Calico понадобятся `kubectl v1.31.14` и официальный исходный артефакт. Скачивание ниже обращается только к публичному репозиторию. В macOS установлен `shasum`, в Linux можно использовать `sha256sum -c`.

```sh
curl -fsSL https://raw.githubusercontent.com/projectcalico/calico/v3.29.7/manifests/calico-vxlan.yaml -o "$work/calico-vxlan.yaml"
(cd "$work" && echo 'a88c69f912cd66242fa387a182e5e633ab8468aa626fde9f92526448671a9cbc  calico-vxlan.yaml' | shasum -a 256 -c)
kubectl kustomize "$work" > "$work/calico-rendered.yaml"
python tests/check_render.py "$work" "$work/calico-rendered.yaml"
```

На Linux с kubeadm v1.31.14 дополнительно выполните `kubeadm config validate --config "$work/kubeadm-init.yaml"` и аналогичную команду для `kubeadm-join.yaml`. Роль запускает эту проверку на целевом узле перед соответствующей операцией. Дополнительные линтеры устанавливаются в venv командой `python -m pip install ansible-lint==26.11.1 yamllint==1.38.0`. Запустите `ansible-lint --offline playbooks roles tests/render.yml` и `yamllint -d '{extends: default, rules: {line-length: {max: 160}}}' playbooks roles inventory/pilot/group_vars tests/render.yml`.

## Диагностика и ограничения

- **SSH timeout или reset.** Сверьте `jump_host`, TCP 22, публичный адрес источника и маршрут к bastion. Для входа на обе VM проверьте ProxyJump и ключи обоих участков. [Сетевая политика Pilot](../../doc/network-access.md)
- **NTP, DNS или registry.** Проверяйте `timedatectl show -p NTPSynchronized`, резолвер и HTTPS с проблемной VM. В Terraform разрешены DNS к резолверу подсети и исходящие TCP 80/443. Отдельного egress UDP 123 нет. При подтверждённой блокировке предложите правило от узлов к фактическому серверу времени.
- **Partial kubeadm state или чужой runtime.** Изучите `journalctl -u kubelet -u containerd`, `sudo crictl --runtime-endpoint unix:///run/containerd/containerd.sock ps -a`, PKI, manifests, etcd и регистрацию Node. Код останавливается для решения владельца о восстановлении. Наличие единственного файла не подтверждает работоспособность.
- **Worker NotReady, тайм-аут DNS или MTU.** Проверьте `calico-node`, CoreDNS, единственный IPPool и `ip -d link show vxlan.calico` на обеих VM. SG должны пропускать UDP 4789 между узлами, TCP 6443 к Control Plane, TCP 10250 от Control Plane. Если хосты видят API, а Pods — нет, отдельно проверьте фактический исходный адрес потока к API после трансляции. [Порты Kubernetes](https://kubernetes.io/docs/reference/networking/ports-and-protocols/) · [MTU Calico](https://docs.tigera.io/calico/latest/networking/configuring/mtu)
- **Архивные зависимости.** Проверка TLS, SHA-256 APT keys и Calico артефакта включена. Ротация ключа или исчезновение pinned пакета требует ревью источника и обновления pin. Образы runtime и smoke привязаны к версиям. Репозиторий проекта не хранит зеркало образов.
- **Границы Pilot.** Один Control Plane означает одну точку отказа etcd/API. Состояние хостов меняется только при отдельных запусках владельца. Параллельные запуски deployment для одного Pilot проводить последовательно, чтобы две операции bootstrap не стартовали одновременно.

Для отдельного хоста infra-01 описаны установка PostgreSQL, pgvector и RabbitMQ, Vault, сеть, проверки, ротация и восстановление. [Инфраструктурные сервисы](../../doc/infrastructure-services.md)
