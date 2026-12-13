# Запуск и сопровождение Pilot

## Подготовка оператора

Команды приведены для запуска из `infra/terraform`. Используйте Terraform `1.17.x`, доступ к выбранному каталогу Yandex Cloud, существующую пару SSH-ключей и закреплённый образ Debian 12 x86_64. Первичная установка Provider требует доступа к Registry или настроенному зеркалу. Для стандартной конфигурации нужны квоты на три VM, 8 vCPU, 16 ГБ RAM, 140 ГБ SSD, сетевые ресурсы и один публичный IPv4. [Версии](../infra/terraform/versions.tf) · [Требования окружения](../infra/terraform/environments/pilot/README.md)

```sh
cd infra/terraform
umask 077
cp -n environments/pilot/terraform.tfvars.example terraform.tfvars
```

Команда `cp -n` сохраняет существующий файл. Выберите значения по активному профилю `yc` и проверьте целевой каталог:

```sh
yc config get cloud-id
yc config get folder-id
yc compute image get-latest-from-family debian-12 --folder-id standard-images
```

В `terraform.tfvars` задайте обязательные `cloud_id`, `folder_id`, `image_id` и `ssh_public_key`. В `image_id` поместите поле `id` образа. В `ssh_public_key` укажите строку из файла `.pub`. Для первого входа задайте `bootstrap_ssh_enabled = true` и `trusted_ssh_cidr`. По умолчанию пользователь — `ansible`, зона — `ru-central1-d`, внешний SSH выключен. [Пример параметров](../infra/terraform/environments/pilot/terraform.tfvars.example) · [Выбор CIDR](network-access.md)

## Локальные тесты

```sh
terraform fmt -check -recursive
terraform init -backend=false -lockfile=readonly
terraform validate
terraform test
terraform graph
```

Все семь сценариев используют `mock_provider "yandex"` и `command = plan`. Для тестов не нужен облачный токен. При успешном запуске Terraform выводит `7 passed, 0 failed`. Команда `graph` выводит зависимости в формате DOT.

| Сценарий | Проверка |
|---|---|
| `bootstrap_inventory_and_security` | Три профиля VM, private IP, ролевые группы, настройки ProxyJump и политика входа на `infra-01` в режиме bootstrap |
| `vpn_inventory_and_security` | Удаление публичного SSH при сохранении правила WireGuard и переключение адреса jump host |
| `reject_overlapping_services` | Конфликт Service CIDR с диапазоном VM отклоняется |
| `reject_public_ssh` | Для bootstrap отклоняется `0.0.0.0/0` |
| `reject_missing_ssh_source` | Включение bootstrap без доверенного источника отклоняется |
| `network_routes` | Подсеть связана с таблицей, где маршрут по умолчанию указывает на NAT Gateway |
| `private_vm_bootstrap` | Приватный NIC, параметры VM и диска, выбор SG и поля отрендеренного cloud-init |

Эти проверки подтверждают свойства конфигурации. Загрузка ОС, фактическая маршрутизация и SSH требуют проверки на созданных VM. [Исходный набор тестов](../infra/terraform/environments/pilot/tests/pilot.tftest.hcl)

## Развёртывание владельцем

Владелец запускает облачный план и принимает решение о создании платных ресурсов. Пример использует краткоживущий IAM-токен текущего профиля. Для сервисного аккаунта Provider также поддерживает `YC_SERVICE_ACCOUNT_KEY_FILE` с путём к ключу вне репозитория. [Аутентификация Provider](https://yandex.cloud/ru/docs/terraform/quickstart)

```sh
export YC_TOKEN="$(yc iam create-token)"
terraform init -lockfile=readonly
terraform workspace show
terraform plan -out=pilot.tfplan
terraform show pilot.tfplan
```

В пустом целевом окружении ожидаются 11 создаваемых ресурсов. Проверьте три hostname, их private IP и единственный публичный IPv4 на `infra-01`. Для уже существующего Pilot оцените каждое изменение и каждую замену диска или VM. После одобрения плана следующая команда применяет сохранённые изменения сразу, без дополнительного подтверждения Terraform.

```sh
terraform apply pilot.tfplan
terraform output -json hosts
terraform output -json groups
terraform output -json network
```

### Проверка после первого запуска

```sh
jump_ip="$(terraform output -raw jump_host)"
ssh "ansible@$jump_ip" 'cloud-init status --wait && python3 --version'
ssh -J "ansible@$jump_ip" ansible@10.100.10.10 'hostname && cloud-init status --wait'
ssh -J "ansible@$jump_ip" ansible@10.100.10.11 'hostname && cloud-init status --wait'
```

При первом входе сверьте host keys. Для двух приватных машин ожидаются hostname `k8s-control-01` и `k8s-worker-01`. Внутри каждой VM проверьте `sudo sshd -T` и наличие значений `permitrootlogin no`, `passwordauthentication no` и `kbdinteractiveauthentication no`. Если меняли `admin_user` или подсеть, используйте фактические значения из output `hosts`.

### Что получает Ansible

Выход `hosts` — карта по hostname. Для каждого хоста она содержит `role`, `instance_id`, `fqdn`, `private_ip`, `public_ip`, `ansible_host`, `ansible_user` и `ansible_ssh_common_args`. У приватных узлов `public_ip = null`. Выход `groups` задаёт принадлежность к группам `control_plane`, `worker` и `infra`. Эти структуры служат входом для сборки Ansible Inventory. Готовый inventory-файл Terraform на диск не записывает. [Outputs](../infra/terraform/outputs.tf)

## State и изменения

Для `default` workspace локальный State расположен в `infra/terraform/environments/pilot/terraform.tfstate`. Именованные workspaces используют `environments/pilot/terraform.tfstate.d/` относительно `infra/terraform`. Две точки запуска открывают одни HCL-файлы через относительные символические ссылки и используют один путь к State **при одинаковом workspace**. Выбор workspace и автоматическая загрузка `terraform.tfvars` зависят от каталога запуска. Если сменили каталог, проверьте `terraform workspace show` и явно передайте путь к тем же значениям через `-var-file`. [Local backend](../infra/terraform/backend.tf)

Один оператор хранит State и его резервную копию с ограниченными правами. Копия State сохраняет привязку Terraform к ресурсам; данные PostgreSQL и RabbitMQ требуют собственной резервной копии перед заменой `infra-01`. Локальные tfvars, State, сохранённый план и credentials исключаются из публикации. В Git предназначены HCL, пример параметров и dependency lock. [Правила проекта](../Agents.md) · [Исключения Git](../.gitignore)

Изменения выполняются в ветке задачи после проверки рабочего дерева. Для текущей инфраструктуры согласована `feature/infra` без Task ID. Перед приёмкой выполняются локальные проверки и Self Review. Облачный `plan` с реальными credentials, `apply`, `destroy`, операции изменения State, commit и push требуют отдельного разрешения владельца. Решение о merge и окончательной приёмке также остаётся у владельца. [Правила DevOps](../agents/devops/Agents.md)

## Если подключение не работает

| Наблюдение | Что проверить в первую очередь |
|---|---|
| Таймаут первого SSH на `infra-01` | Используется внешний `jump_host`, bootstrap включён, TCP 22 разрешён с фактического внешнего IP рабочей станции. |
| SSH отвечает `Permission denied (publickey)` | Проверьте `admin_user` и соответствие локального приватного ключа публичному ключу из cloud-init. |
| Доступ к jump host есть, а к Worker нет | Сверьте `ansible_host`, настройки ProxyJump и оба правила TCP 22 между `infra-01` и Worker. |
| Cloud-init сообщает об ошибке или Python отсутствует | Проверьте `cloud-init status --long`, журнал `/var/log/cloud-init-output.log`, DNS и исходящий HTTP/HTTPS с этой VM. |
| После отключения bootstrap SSH недоступен | Проверьте handshake WireGuard и маршрут административного пира к `10.100.10.20/32`. Убедитесь, что host firewall разрешает TCP 22 с этого пира через `wg0`. |
| План предлагает повторно создать все VM | До применения сверьте workspace, каталог Yandex Cloud, путь к State и файл переменных с предыдущим запуском. |

### Bootstrap SSH на macOS

При первом подключении к Pilot Mac использовал два сетевых пути. Обычный маршрут к публичному IP `infra-01` проходил через `utun8`. TCP-соединение устанавливалось, затем клиент получал сброс до приветствия SSH-сервера. При прямом выходе через Wi-Fi у Mac был другой внешний IPv4. Действующее правило `bootstrap-ssh` разрешало только адрес, который показывал обычный HTTPS-запрос. Пакеты TCP 22 с прямого Wi-Fi не проходили, и `nc` завершался по таймауту. После согласования разрешённого `/32` с выбранным путём владелец подтвердил успешный вход через Wi-Fi. Источник сброса на пути через `utun8` установлен не был.

**1. Определите маршрут и внешний адрес выбранного интерфейса.** Выполните в каталоге запуска Terraform, пока включён bootstrap. Найдите устройство Wi-Fi в выводе `networksetup` и подставьте его имя в `wifi_if`. В этом случае им был `en0`.

```sh
jump_ip="$(terraform output -raw jump_host)"
route -n get "$jump_ip" | grep interface
networksetup -listallhardwareports
wifi_if=en0
wifi_ip="$(curl -4fsS --noproxy '*' --interface "$wifi_if" --max-time 10 https://api.ipify.org)" &&
  printf 'trusted_ssh_cidr = "%s/32"\n' "$wifi_ip"
```

**2. Сверьте разрешение с фактическим правилом.** Скопируйте напечатанную строку на место `trusted_ssh_cidr` в рабочем `terraform.tfvars`. Проверьте через `terraform console`, какое значение подхватил Root. В консоли Yandex Cloud откройте сетевой интерфейс `infra-01` и его SG: ingress-правило `bootstrap-ssh` должно разрешать TCP 22 с выбранного адреса.

```sh
printf '%s\n' 'var.trusted_ssh_cidr' | terraform console
terraform plan -out=ssh-wifi.tfplan
terraform show ssh-wifi.tfplan
```

Если требуется смена адреса, владелец проверяет замену CIDR в правиле и применяет сохранённый план командой `terraform apply ssh-wifi.tfplan`. `No changes` означает, что текущая конфигурация совпала с состоянием облака. Выбор сетевого пути клиентом Terraform не проверяет.

**3. Проверьте вход по тому же пути.** Штатный `/usr/bin/nc` в macOS поддерживает `-b` для привязки сокета к интерфейсу. Команда ниже выполняет прямой SSH к `infra-01`. `ProxyCommand` здесь только выбирает интерфейс для TCP-соединения.

```sh
ssh -4 -p 22 -o ConnectTimeout=10 \
  -o "ProxyCommand=/usr/bin/nc -4 -v -b $wifi_if -G 8 %h %p" \
  "ansible@$jump_ip" 'hostname && whoami'
```

При стандартном пользователе успешный результат — `infra-01` и `ansible`. Строка `Local version string` относится к клиенту; получение SSH-приветствия подтверждает `Remote protocol version` в выводе `ssh -vv`. Сообщение `UNKNOWN port 65535` в этом случае появилось после закрытия канала `ProxyCommand`; ошибку TCP показал сам `nc -v`. Порт назначения остаётся 22. Для сравнения с WSL также указывайте `-p 22`: в первом запуске его клиент выбрал 10800.
