# KubeSentinel AI — Pilot в Yandex Cloud

Окружением Pilot можно управлять из `infra/terraform` и `infra/terraform/environments/pilot`. Оба каталога используют одну конфигурацию ресурсов и один local State для выбранного Terraform workspace. Команды ниже приведены для `environments/pilot`. При запуске из `infra/terraform` используйте `terraform fmt -check -recursive` для проверки форматирования и `environments/pilot/terraform.tfvars.example` как образец. Храните рабочий `terraform.tfvars` в выбранном каталоге запуска. Чтобы использовать его из второго каталога, укажите путь через `terraform plan -var-file=...`.

## Ресурсы

| Hostname | Роль | Private IPv4 | vCPU | RAM | Boot SSD |
|---|---|---|---:|---:|---:|
| `k8s-control-01` | Control Plane | `10.100.10.10` | 2 | 4 ГБ | 40 ГБ |
| `k8s-worker-01` | Worker | `10.100.10.11` | 4 | 8 ГБ | 60 ГБ |
| `infra-01` | Инфраструктурные сервисы и jump host | `10.100.10.20` | 2 | 4 ГБ | 40 ГБ |

Все VM используют Debian 12 x86_64, `standard-v3`, 100% vCPU и `network-ssd`. Размещение по умолчанию — `ru-central1-d`. Каждая VM получает одну ролевую SG. Статический внешний IPv4 закрепляется за `infra-01`. Для остальных VM таблица маршрутов подсети `kubesentinel-subnet` направляет `0.0.0.0/0` через NAT Gateway. В свежем окружении конфигурация описывает 11 Terraform-ресурсов, включая три VM с вложенными загрузочными дисками. [Схема VM](https://raw.githubusercontent.com/yandex-cloud/terraform-provider-yandex/v0.264.0/docs/resources/compute_instance.md) · [NAT Gateway](https://yandex.cloud/ru/docs/vpc/concepts/gateways)

| Назначение | CIDR |
|---|---|
| VM в `kubesentinel-vpc` | `10.100.10.0/24` |
| WireGuard | `10.200.20.0/24` |
| Kubernetes Pods | `10.244.0.0/16` |
| Kubernetes Services | `10.96.0.0/16` |

Исходный Service CIDR `10.96.0.0/12` включает адреса всех VM. В конфигурации применён согласованный `/16`, а валидация проверяет пересечения всех четырёх диапазонов. На этапе Ansible передайте согласованные значения в kubeadm, Calico и WireGuard. VPC создаёт только подсеть VM. Внутренние SG-правила используют адреса из той же карты узлов, что и Compute Module, поэтому группы можно создать до VM. [Требование Kubernetes к Service CIDR](https://kubernetes.io/docs/reference/command-line-tools-reference/kube-apiserver/)

## Сетевой доступ

| Инициатор → получатель | Разрешённый поток |
|---|---|
| `trusted_ssh_cidr` → публичный адрес `infra-01` | Bootstrap SSH TCP 22, только при `bootstrap_ssh_enabled = true` |
| Внешние `wireguard_peer_cidrs` → `infra-01` | UDP 51820 для handshake, если задан хотя бы один адрес пира |
| `infra-01` → узлы Kubernetes | SSH TCP 22 для ProxyJump |
| Оба узла Kubernetes и `infra-01` → Control Plane | Kubernetes API TCP 6443 |
| Control Plane → kubelet на узлах | TCP 10250 |
| Control Plane ↔ Worker | Calico VXLAN UDP 4789 |
| Узлы Kubernetes → `infra-01` | Публикация Collector в RabbitMQ по AMQPS TCP 5671 |
| Все VM → DNS подсети | UDP/TCP 53 на `10.100.10.2` при стандартной адресации |
| Все VM → репозитории и registry | TCP 80 и 443. TCP 80 также обеспечивает доступ cloud-init к metadata по адресу `169.254.169.254`. |

Для трафика Collector к брокеру ожидается SNAT Pod → private IP узла на этапе настройки Calico. Локальные workers получают доступ к PostgreSQL TCP 5432 и RabbitMQ TCP 5671 через WireGuard, который завершается на самой `infra-01`. Облачная SG видит внешний UDP-пакет. В Ansible потребуются bind-адреса сервисов, TLS для AMQPS и host firewall на `wg0`, ограничивающий доступ по VPN-адресам пиров. Публичные правила для PostgreSQL, AMQP и RabbitMQ Management отсутствуют. Terraform готовит хосты и сетевые политики; установку сервисов выполняет последующий этап. [Security Groups](https://yandex.cloud/ru/docs/vpc/concepts/security-groups) · [DNS resolver](https://yandex.cloud/en/docs/dns/concepts/dns-resolver) · [Calico VXLAN](https://docs.tigera.io/calico/latest/getting-started/kubernetes/requirements)

## Подготовка

1. Используйте Terraform `1.17.x`, Provider `0.264.0` и существующий каталог Yandex Cloud с правами на Compute и VPC. В выбранной зоне потребуются свободные 8 vCPU, 16 ГБ RAM, 140 ГБ SSD, три VM и один статический внешний IPv4. Проверьте также квоты VPC и отсутствие пересечений с маршрутами рабочей станции и VPN. [Квоты Compute](https://yandex.cloud/ru/docs/compute/concepts/limits) · [Квоты VPC](https://yandex.cloud/ru/docs/vpc/concepts/limits)
2. Выберите доступный образ командой `yc compute image get-latest-from-family debian-12 --folder-id standard-images` и сохраните его ID. Закреплённый ID позволяет контролировать замену образа. Для входа через SSH нужен образ с поддержкой cloud-init и доступом через ключ из metadata. [Debian 12](https://yandex.cloud/en/marketplace/products/yc/debian-12)
3. Для первого развёртывания подготовьте локальные параметры. Адреса из примера зарезервированы для документации. Укажите реальные внешние адреса оператора и WireGuard-пиров. Учитывайте публичный адрес выхода оператора за NAT. Если bootstrap выключен до настройки VPN, первоначальный публичный SSH будет закрыт.

```sh
umask 077
cp terraform.tfvars.example terraform.tfvars
```

| Переменная | Значение |
|---|---|
| `cloud_id`, `folder_id`, `image_id` | Обязательные идентификаторы окружения и зафиксированного образа |
| `ssh_public_key` | Обязательная строка OpenSSH public key |
| `admin_user`, `zone` | По умолчанию `ansible`, `ru-central1-d` |
| `bootstrap_ssh_enabled`, `trusted_ssh_cidr` | По умолчанию `false`, `null`. Для первоначального доступа задать `true` и доверенный IPv4 CIDR. |
| `wireguard_peer_cidrs` | Множество внешних IPv4 CIDR пиров. По умолчанию пустое. |
| `address_plan` | Объект со значениями `subnet`, `vpn`, `pods`, `services` из таблицы адресации |

## Локальная проверка

Для форматирования и проверки выберите Pilot и три его модуля. Terraform Registry нужен для первичной установки закреплённого Provider. Для тестов используется mock Provider, все тестовые запуски имеют `command = plan`.

```sh
terraform fmt -check -recursive . ../../modules/network ../../modules/security ../../modules/compute
terraform init -backend=false -lockfile=readonly
terraform validate
terraform test
terraform graph
```

## Ручное развёртывание владельцем

Для облачного запуска передайте краткоживущий IAM-токен через окружение `YC_TOKEN` либо задайте `YC_SERVICE_ACCOUNT_KEY_FILE` с путём к авторизованному ключу вне репозитория. Используйте учётную запись с правами на целевой каталог. [Аутентификация Provider](https://yandex.cloud/ru/docs/terraform/quickstart)

Используется стандартный local backend. Храните рабочий каталог на зашифрованном диске с ограниченным доступом и делайте защищённую копию state перед последующими изменениями. Один оператор работает с одной копией state. Совместная эксплуатация потребует backend с блокировкой и отдельного согласования миграции.

После отдельного решения о развёртывании владелец может выполнить следующие команды. Проверьте целевые ресурсы и их стоимость перед применением сохранённого плана.

```sh
terraform init -lockfile=readonly
terraform plan -out=pilot.tfplan
terraform show pilot.tfplan
terraform apply pilot.tfplan
terraform output -json hosts
terraform output -json groups
```

## Первый доступ и смена маршрута SSH

Если на MacBook настроен VPN, сначала сверьте внешний IPv4 выбранного интерфейса с `trusted_ssh_cidr`. В Pilot проверенный способ прямого входа через Wi-Fi использует один интерфейс и для определения IPv4, и для SSH. [Диагностика bootstrap SSH на macOS](../../../../doc/operations.md#bootstrap-ssh-на-macos)

При стандартном пользователе и адресации, после первого запуска и с загруженным на рабочей станции ключом:

```sh
jump_ip=$(terraform output -raw jump_host)
ssh "ansible@${jump_ip}" 'cloud-init status --wait && python3 --version'
ssh -J "ansible@${jump_ip}" ansible@10.100.10.10 'cloud-init status --wait && python3 --version'
ssh -J "ansible@${jump_ip}" ansible@10.100.10.11 'cloud-init status --wait && python3 --version'
```

Сверьте host keys при первом входе. На каждой VM проверьте эффективную конфигурацию через `sudo sshd -T`. Ожидаемые значения — `permitrootlogin no`, `passwordauthentication no`, `kbdinteractiveauthentication no`.

После подготовки WireGuard через Ansible настройте у административного пира маршрут к `10.100.10.20/32` через туннель и разрешите SSH этого пира на сервере. При ещё действующем bootstrap откройте **новые SSH-сеансы** к `ansible@10.100.10.20` и затем к одному из узлов через этот jump host. После успешной проверки задайте `bootstrap_ssh_enabled = false`, проверьте изменения плана и примените их в рамках разрешённой операции. У `infra-01` сохранится публичный IP для WireGuard. Output `jump_host` переключится на private IP.

`hosts` содержит переменные хоста для сборки Ansible Inventory, включая `ansible_host`, `ansible_user`, `ansible_ssh_common_args`, роль, ID, FQDN и адреса. `groups` сопоставляет роли с hostname, `network` возвращает ID сетевых ресурсов. Для администрирования Kubernetes API через SSH-туннель используйте private IP или DNS-имя Control Plane как TLS server name в kubeconfig.

## Ограничения Pilot

Один Control Plane, один Worker и один инфраструктурный сервер размещаются в одной зоне. Локальные тесты проверяют конфигурацию и отрендеренный cloud-init. Работу SSH, VPN, выхода через NAT, установку пакетов и запуск служб подтверждает проверка на реальных VM после развёртывания. Загрузочные диски относятся к жизненному циклу VM. Перед заменой `infra-01` с данными PostgreSQL/RabbitMQ потребуется резервная копия данных отдельно от Terraform State.

Модули и их интерфейсы описаны в [Network](../../modules/network/README.md), [Security](../../modules/security/README.md) и [Compute](../../modules/compute/README.md).
