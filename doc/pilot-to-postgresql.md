# Pilot с нуля до PostgreSQL

В конце этого руководства вы выполните SQL-запрос к базе `kubesentinel` и увидите версию расширения `vector`. Terraform создаёт три VM в Yandex Cloud. PostgreSQL и RabbitMQ запускаются вместе через Docker Compose на `infra-01`. Для запуска базы достаточно настроить эту VM. Если нужен и Kubernetes, выполните дополнительный шаг в разделе 3.

## 1. Подготовьте рабочую станцию и параметры Pilot

Для нового стенда понадобятся каталог Yandex Cloud с подключённым биллингом и правами на Compute и VPC, настроенный профиль `yc`, Terraform 1.17.x, Git, OpenSSH и Python 3.13–3.15 с `venv`. Для выпуска собственных сертификатов ниже используется OpenSSL 3. Стандартный Pilot занимает 8 vCPU, 16 ГБ RAM, 140 ГБ SSD и один публичный IPv4. [Настройка Terraform для Yandex Cloud](https://yandex.cloud/ru/docs/terraform/quickstart)

При первом использовании настройте профиль командой `yc init`. Если нужна новая пара SSH-ключей, создайте её командой `ssh-keygen -t ed25519 -f ~/.ssh/kube-advisor-pilot` со свободным именем файла и загрузите ключ через `ssh-add ~/.ssh/kube-advisor-pilot`.

Команды выполняйте в одном терминале рабочей станции. Для **нового** стенда возьмите реализацию из ветки `feature/infra`. Для уже созданного стенда откройте прежний рабочий каталог с его Terraform state и перейдите в `infra/terraform`.

```sh
git clone --branch feature/infra https://github.com/freemax-0602/kube-advisor.git kube-advisor-pilot
cd kube-advisor-pilot/infra/terraform
umask 077
cp -n environments/pilot/terraform.tfvars.example terraform.tfvars
yc config get cloud-id
yc config get folder-id
yc compute image get-latest-from-family debian-12 --folder-id standard-images
```

Откройте `terraform.tfvars` в редакторе и заполните значения.

| Переменная | Что указать |
|---|---|
| `cloud_id`, `folder_id` | Значения текущего профиля `yc` для каталога Pilot |
| `image_id` | Поле `id` образа Debian 12 x86_64 из вывода команды |
| `ssh_public_key` | Одну строку из вашего OpenSSH-файла `.pub`. Соответствующий ключ должен быть доступен SSH-клиенту на рабочей станции |
| `bootstrap_ssh_enabled` | `true` для первого входа по SSH |
| `trusted_ssh_cidr` | Внешний IPv4, с которого пойдёт SSH, с маской `/32` |
| `wireguard_peer_cidrs` | `[]` при первом запуске через SSH |

На Mac при прямом выходе через Wi-Fi адрес можно получить командой ниже. При включённом VPN проверьте, что SSH идёт через тот же интерфейс. [Проверка маршрута SSH на macOS](https://github.com/freemax-0602/kube-advisor/blob/feature/infra/doc/operations.md#bootstrap-ssh-на-macos)

```sh
wifi_if=$(networksetup -listallhardwareports | awk '/Hardware Port: Wi-Fi/{getline; print $2; exit}')
wifi_ip=$(curl -4fsS --noproxy '*' --interface "$wifi_if" --max-time 10 https://api.ipify.org) &&
  printf 'trusted_ssh_cidr = "%s/32"\n' "$wifi_ip"
```

## 2. Создайте VM и проверьте SSH

```sh
export YC_TOKEN="$(yc iam create-token)"
terraform init -lockfile=readonly
terraform validate
terraform workspace show
terraform plan -out=pilot.tfplan
```

Для первого запуска ожидается workspace `default`. Сверьте в плане три VM — `k8s-control-01`, `k8s-worker-01`, `infra-01` — и внешний адрес у `infra-01`. Когда план соответствует выбранному каталогу и ресурсам, примените его. Эта команда создаёт платные облачные ресурсы.

```sh
terraform apply pilot.tfplan
jump_ip=$(terraform output -raw jump_host)
infra_ip=$(terraform output -json hosts | python3 -c 'import json,sys; print(json.load(sys.stdin)["infra-01"]["private_ip"])')
```

При первом входе сравните предложенный SSH fingerprint с полученным через доверенный канал, например в консоли VM командой `ssh-keygen -E sha256 -lf /etc/ssh/ssh_host_ed25519_key.pub`. Команды ниже используют стандартного пользователя `ansible`.

```sh
ssh -4 -p 22 -o HostKeyAlgorithms=ssh-ed25519 -o StrictHostKeyChecking=ask "ansible@$jump_ip" \
  'cloud-init status --wait && sudo -n true && hostname'
```

Продолжайте, когда увидите `infra-01`. Сохраните локальный state в `environments/pilot/terraform.tfstate` и его защищённую резервную копию для дальнейшей работы с этим стендом.

## 3. Постройте inventory для Ansible

```sh
cd ../ansible
python3 --version
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-controller.txt
ansible-galaxy collection install -r requirements.yml
terraform -chdir=../terraform output -json > terraform-output.json &&
  python scripts/generate_inventory.py terraform-output.json inventory/pilot/hosts.yml &&
  ansible-inventory -i inventory/pilot/hosts.yml --graph
```

В группе `infrastructure` должен быть только `infra-01`. Группа `kubernetes` содержит Control Plane и Worker. Для установки базы переходите к разделу 4.

<details>
<summary>Дополнительно — развернуть Kubernetes на двух остальных VM</summary>

Для стандартного адресного плана подтвердите SSH fingerprints обоих узлов по тому же правилу, что и для bastion. Затем запустите playbook кластера.

```sh
ssh -p 22 -J "ansible@$jump_ip:22" -o HostKeyAlgorithms=ssh-ed25519 -o StrictHostKeyChecking=ask ansible@10.100.10.10 hostname
ssh -p 22 -J "ansible@$jump_ip:22" -o HostKeyAlgorithms=ssh-ed25519 -o StrictHostKeyChecking=ask ansible@10.100.10.11 hostname
ansible-playbook -i inventory/pilot/hosts.yml playbooks/kubernetes.yml
ansible control_plane -i inventory/pilot/hosts.yml -b -m command \
  -a 'kubectl --kubeconfig=/etc/kubernetes/admin.conf get nodes -o wide'
```

Ожидаемый результат — `k8s-control-01` и `k8s-worker-01` в состоянии `Ready`.

</details>

## 4. Заполните Ansible Vault

Playbook проверяет пароли и TLS обоих сервисов до установки Docker. Подготовьте публичный сертификат CA и две отдельные пары PEM-сертификат/ключ — для PostgreSQL и RabbitMQ. Каждый сертификат должен иметь назначение `serverAuth` и IP SAN с адресом из `$infra_ip`.

<details>
<summary>Если сертификатов ещё нет — выпустить их для нового Pilot</summary>

Проверьте `openssl version`. Если на Mac выбран LibreSSL, переключите текущий терминал на установленный Homebrew OpenSSL 3 командой `export PATH="$(brew --prefix openssl@3)/bin:$PATH"`.

Выполните на рабочей станции. OpenSSL запросит пароль нового ключа CA, затем этот же пароль для подписи каждого сертификата. Каталог PKI создаётся вне репозитория. Сохраните его и пароль CA в защищённом месте. [Создание запросов](https://docs.openssl.org/3.0/man1/openssl-req/) · [Подпись сертификатов](https://docs.openssl.org/3.0/man1/openssl-x509/)

```sh
pki_dir=$(mktemp -d "$HOME/kube-advisor-pki.XXXXXXXX")
(
  set -e
  cd "$pki_dir"
  openssl req -x509 -newkey rsa:3072 -sha256 -days 3650 -subj '/CN=kube-advisor Pilot CA' \
    -addext 'basicConstraints=critical,CA:TRUE' -addext 'keyUsage=critical,keyCertSign,cRLSign' \
    -keyout ca.key -out ca.crt
  for service in postgresql rabbitmq; do
    openssl req -new -newkey rsa:2048 -noenc -subj "/CN=$service" \
      -keyout "$service.key" -out "$service.csr"
    printf '%s\n' 'basicConstraints=CA:FALSE' 'extendedKeyUsage=serverAuth' \
      "subjectAltName=IP:$infra_ip" > leaf.ext
    openssl x509 -req -in "$service.csr" -CA ca.crt -CAkey ca.key -CAcreateserial \
      -days 365 -sha256 -extfile leaf.ext -out "$service.crt"
    openssl verify -purpose sslserver -verify_ip "$infra_ip" -CAfile ca.crt "$service.crt"
  done
)
printf 'Каталог PKI: %s\n' "$pki_dir"
```

Обе проверки должны вернуть `OK`. Файл `ca.key` хранится на стороне владельца.

</details>

Из `infra/ansible` создайте зашифрованный Vault по шаблону и откройте его в редакторе. Пароль Vault задаётся в приглашении Ansible. Для существующего зашифрованного Vault команда откроет его на редактирование.

```sh
vault_file=inventory/pilot/group_vars/infrastructure/vault.yml
if [ ! -s "$vault_file" ]; then
  ansible-vault encrypt --output "$vault_file" "$vault_file.example"
fi
ansible-vault edit "$vault_file"
```

Заполните три словаря шаблона. Для восьми учётных записей сгенерируйте в менеджере паролей восемь разных паролей по 32–128 символов из набора `A–Z a–z 0–9 _ -`.

| Словарь | Значения |
|---|---|
| `vault_infra_pg` | Пароли `postgres`, `ks_app`, `ks_migrator` |
| `vault_infra_rmq` | Пароли `ks_admin`, `ks_collector`, `ks_snapshot_worker`, `ks_audit_api`, `ks_audit_worker` |
| `vault_infra_tls` | В `ca` поместите содержимое `ca.crt`. Во вложенные `postgresql.cert` и `postgresql.key` — содержимое соответствующих `.crt` и `.key`. Аналогично заполните пару `rabbitmq`. Для каждого PEM используйте YAML-блок `|` с отступом для всех строк |

## 5. Запустите сервисы и выполните SQL-запрос

Из `infra/ansible` запустите preflight. При `failed=0` и `unreachable=0` выполните второй вызов. Он установит Docker на `infra-01`, запустит оба контейнера, настроит базу и расширение `vector` и проверит сервисы.

```sh
ansible-playbook -i inventory/pilot/hosts.yml playbooks/infrastructure.yml --ask-vault-pass --tags preflight
```

```sh
ansible-playbook -i inventory/pilot/hosts.yml playbooks/infrastructure.yml --ask-vault-pass
```

Проверьте PostgreSQL с рабочей станции. Команда запускает `psql` внутри контейнера от пользователя `postgres` через локальный Unix-сокет.

```sh
ssh -p 22 "ansible@$jump_ip" \
  'sudo docker compose -f /opt/kubesentinel/infrastructure/compose.yaml exec -T --user postgres postgresql psql -X -v ON_ERROR_STOP=1 -d kubesentinel' <<'SQL'
SELECT current_database(), extversion FROM pg_extension WHERE extname = 'vector';
SQL
```

Ожидается одна строка с базой `kubesentinel` и версией `vector` `1.0.0`. Пустой результат означает, что подключение к базе удалось, но расширение в ней отсутствует.
