# PostgreSQL, pgvector и RabbitMQ на infra-01

## Размещение и версии

Ansible получает SSH-адрес и `private_ip` из существующего inventory, выбирает единственный узел группы `infrastructure` и сверяет hostname, адрес интерфейса, ОС и архитектуру. На этом хосте работает один Compose project `kubesentinel-infra`. Узлы kubeadm продолжают использовать свой containerd. Одноузловой Pilot имеет общую точку отказа для SSH bastion, базы и брокера.

```mermaid
flowchart LR
  K["Collector Pod"] -->|"Calico SNAT · AMQPS 5671"| R
  W["WSL / администратор"] -->|"SSH с проверкой host key"| T["infra-01 · tunnel"]
  T -->|"127.0.0.1:5432 · TLS"| P["PostgreSQL + vector"]
  T -->|"private IP:5671 · TLS"| R["RabbitMQ"]
  T -->|"127.0.0.1:15672"| R
  P --> V1[(postgresql_data)]
  R --> V2[(rabbitmq_data)]
```

| Компонент | Зафиксированная версия | Основание |
|---|---|---|
| PostgreSQL / pgvector | 17.12 / 1.0.0, Bookworm, linux/amd64 | Готовая сборка проекта pgvector на официальном Postgres. Digest удерживает точный patch PostgreSQL внутри тега pg17. |
| RabbitMQ | 4.4.1-management, linux/amd64 | Официальный образ с совместимым Erlang/OTP. Ветка 4.4 поддерживает OTP 27–29. Фактическую сборку OTP показывает `rabbitmq-diagnostics status`. |
| Docker Engine / Compose / Buildx | 29.10.2 / 5.8.1 / 0.39.1 | Точные Debian package versions и containerd.io 2.4.3 в defaults роли docker_engine. Используется Compose plugin вне Swarm. |
| Ansible | ansible-core 2.22.1, community.docker 5.4.2 | Requirements фиксируют также community.library_inventory_filtering_v1 1.1.5. Управление Compose и сборкой через официальные модули коллекции. |
| Клиенты хоста | Debian python3-psycopg2, python3-pika 1.2.0-1 | psycopg2 для TLS SQL и транзакций, Pika устанавливается только при отдельном smoke. Системные библиотеки получают исправления из Bookworm. |

PG 17 поддерживается upstream. RabbitMQ 4.4.1 включает исправление GHSA-cfvg-5q96-8mhm. Перед выкладкой или обновлением проверьте advisories и просканируйте оба **собранных** образа свежей базой CVE. Проверка upstream-релиза не покрывает все OS packages. [PostgreSQL releases](https://www.postgresql.org/support/versioning/) · [PG 17 security](https://www.postgresql.org/support/security/17/) · [pgvector](https://github.com/pgvector/pgvector/tree/v1.0.0) · [RabbitMQ releases](https://www.rabbitmq.com/release-information) · [совместимость Erlang](https://www.rabbitmq.com/docs/which-erlang) · [RabbitMQ advisory](https://github.com/rabbitmq/rabbitmq-server/security/advisories/GHSA-cfvg-5q96-8mhm)

## Файлы и этапы

| Источник | Ответственность |
|---|---|
| `infra/docker/{postgresql,rabbitmq}` | Минимальные производные образы, конфигурация серверов и healthchecks. Базовые образы передаются по digest. |
| `infra/ansible/inventory/pilot/group_vars/infrastructure` | В `vars.yml` находятся версии, бюджет, названия, права и пути. `vault.yml.example` задаёт структуру секретных полей. |
| `roles/infrastructure_common` | Preflight, подготовка ОС и каталогов, доставка конфигурации, проверка TLS chain, IP SAN и пары сертификат/ключ. |
| `roles/docker_engine` | Signed-by APT, установка и hold согласованного runtime. Конфликт исходного состояния требует ревью. |
| `roles/postgresql`, `roles/rabbitmq` | Подготовка сервисов до Compose, конфигурация через SQL и Management API после готовности. |
| `roles/infrastructure_compose` | Рендер, проверка, сборка отсутствующего image tag, проверка владения volumes, запуск и ожидание health. |
| `roles/infrastructure_verify`, `playbooks/infrastructure*.yml` | Основной запуск, самостоятельная проверка и отдельный опциональный smoke. |

Собственная сборка pgvector на postgres позволила бы выбирать patch независимо и компилировать расширение в отдельной стадии. Для Pilot выбран готовый digest проекта: совпадение ABI обеспечено поставщиком, сборка на VM копирует только конфигурацию. Цена решения — зависимость от сроков публикации pgvector image. Размеры и время сборки сравнивают по факту. Erlang уже находится в официальном RabbitMQ image. Образы используют штатные entrypoint, непривилегированные UID, cap_drop ALL и no-new-privileges. Контейнеры получают только свои файлы TLS. [Postgres image](https://hub.docker.com/_/postgres) · [pgvector image](https://hub.docker.com/r/pgvector/pgvector) · [RabbitMQ image](https://hub.docker.com/_/rabbitmq)

## Модель данных и доступа

* PostgreSQL создаёт UTF-8 кластер при первом запуске на пустом volume. Локальный peer-доступ OS-пользователя postgres нужен для bootstrap и backup. Сетевые клиенты используют TLS и SCRAM-SHA-256. При каждом полном запуске отдельная транзакция сверяет роли, владельца БД, членство, права, схему `app` и расширение `vector` целевой БД.
* `postgres` служит администратором. `ks_owner` — владелец без LOGIN. `ks_migrator` делает `SET ROLE ks_owner` перед DDL в `app`. `ks_app` получает CONNECT, USAGE схемы, DML и права на последовательности будущих объектов этого владельца. Для импортированных таблиц и объектов другого владельца отдельно проверьте ACL. Размерность embeddings и прикладной DDL определяют миграции.
* RabbitMQ сохраняет имя узла `rabbit@rabbitmq` и свой cookie в volume. Bootstrap-конфигурация задаёт администратора для пустого узла. Management API применяет изменения к существующим объектам. `ks_admin` управляет брокером. Для vhost `/kubesentinel` Collector и Audit API могут записывать каждый в свой exchange, Snapshot Worker и Audit Worker могут читать каждый свою очередь. У сервисных пользователей отсутствуют management tags и права configure.
* До утверждения контрактов playbook создаёт vhost, права и политики. Чтобы включить Pilot exchanges, queues и bindings, задайте `infra_enable_topology: true` в переменных окружения. Infrastructure bootstrap объявляет durable classic queues, `cluster.snapshots.exchange` и `audit.requests.exchange`, direct routing keys совпадают с именами очередей. Для каждой очереди есть собственные `.dlx` и `.dlq`. Повтор при выключенном флаге сохраняет ранее установленные DLX. Исправление несовместимых типов существующих очередей требует отдельной миграции.
* Политика ограничивает каждую из четырёх именованных очередей 64 MiB сообщений и возвращает отказ при переполнении. В размер не входят все накладные расходы покоящихся и unacked сообщений. Publisher должен использовать persistent messages и publisher confirms, обрабатывать nack/timeout с ограниченным числом повторов и backoff. Consumer подтверждает сообщение после фиксации результата, дедуплицирует по message ID. Начальный prefetch выбирают малым по числу одновременно обрабатываемых snapshots. TTL вводят после согласования сроков хранения. Для неисправимых сообщений применяется reject без requeue с настроенным DLX. На одном classic broker сбой диска или недоступность DLX может привести к потере данных.

## Бюджет ресурсов

PostgreSQL ограничен 1536 MiB и 1.25 CPU, RabbitMQ — 768 MiB и 0.65 CPU. При 4096 MiB физической памяти остаются 768 MiB для ОС и Docker, 128 MiB под будущий VPN и 896 MiB резерва. `shared_buffers=256MB`, `maintenance_work_mem=64MB`, `work_mem=4MB`, `max_connections=30` ограничивают типичную нагрузку PG. Один запрос может выделить несколько work_mem. `effective_cache_size=1GB` служит оценкой планировщика. fsync и full_page_writes используют штатные настройки надёжности. RabbitMQ блокирует publishers при watermark 384 MiB или остатке места ниже 2 GiB. Жёсткий предел памяти задаёт cgroup. Для каждого контейнера установлена ротация json-file по 10 MiB × 3. Достаточность под нагрузкой и требуемый SSD резерв оценивают по метрикам пилота.

## Каналы доступа

| Источник | Назначение на infra-01 | Проверка |
|---|---|---|
| Ansible controller | SSH TCP 22, host key из доверенного канала | Сверьте SSH fingerprint, доступ по ключу и sudo до запуска. |
| Collector Pod | private IP TCP 5671, AMQPS | Terraform SG разрешает source IP узлов Kubernetes. Проверьте SNAT Calico и реальный адрес клиента в RabbitMQ при приёмке. |
| WSL через SSH | Loopback TCP 5432 PostgreSQL, private IP TCP 5671 AMQPS | TLS-клиент проверяет имя/IP из SAN и доверенный CA. |
| Администратор через SSH | Loopback TCP 15672 | Интерфейс Management доступен в локальном браузере через зашифрованный туннель. |

В существующем Terraform уже есть 5671 с /32 обоих узлов. Внешний адрес Yandex Cloud использует NAT к приватному интерфейсу VM, поэтому для AMQPS существенна также SG. Публичных правил на сервисы нет в HCL. Применённые правила и фактическую доступность проверяет владелец. Прямая публикация 5672 не требуется. До появления VPN используется SSH. Если необходим прямой SQL через VPN, потребуется отдельное решение по binding и фильтрации на wg0.

Docker при старте автоматически управляет bridge, forwarding и правилами NAT. На bastion до установки проверьте действующий `ip route`, `ip rule`, `iptables --version`, `iptables -S FORWARD`, `iptables -S DOCKER-USER` (если цепочка существует) и `nft list ruleset`. Сверьте Docker address pools с VPC, VPN и маршрутами WSL. Проверьте повторно после запуска. Debian iptables-nft может использовать nftables внутри. При нестандартном firewall backend, direct routing или действующей VPN-маршрутизации согласуйте совместимость до изменения хоста. Docker port publishing обрабатывает трафик до части правил UFW/INPUT. [Docker firewall](https://docs.docker.com/engine/network/packet-filtering-firewalls/) · [Yandex Cloud SG](https://yandex.cloud/ru/docs/vpc/concepts/security-groups)

## Первый запуск владельцем

Из корня репозитория перейдите в `infra/ansible`. Используйте существующий inventory от Terraform. При необходимости сформируйте его из сохранённого JSON. Команды ниже выполняет владелец на рабочей станции.

```bash
cd infra/ansible
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-controller.txt
ansible-galaxy collection install -r requirements.yml
# Только если inventory нужно заново сгенерировать
python scripts/generate_inventory.py terraform-output.json inventory/pilot/hosts.yml
ansible-inventory --graph
ansible-playbook playbooks/infrastructure.yml --list-hosts
```

Ожидается ровно `infra-01`. Сверьте SSH host key из доверенного источника. Подготовьте CA и два разных leaf certificate с EKU serverAuth и IP SAN, равным фактическому `private_ip`. Для WSL AMQP через переадресацию удобно добавить DNS SAN `infra-01` и разрешать его локально в loopback, либо указать IP как TLS server name в клиенте. На сервер передаются публичная цепочка CA, leaf certificate и собственный PEM private key каждого сервиса. Закрытый ключ CA хранится у владельца.

### Подготовка Vault

Из `infra/ansible` выполните блок целиком. Для отсутствующего файла или файла нулевой длины он создаёт зашифрованную копию шаблона. Для существующего зашифрованного файла сразу открывается редактор.

```bash
(
  set -e
  umask 077
  vault_file=inventory/pilot/group_vars/infrastructure/vault.yml
  if [ ! -s "$vault_file" ]; then
    ansible-vault encrypt --output "$vault_file" "${vault_file}.example"
  fi
  ansible-vault edit "$vault_file"
)
```

Если `edit` выдаёт `Input is not vault encrypted data` **и файл содержит ваш обычный YAML**, зашифруйте его на месте командой `ansible-vault encrypt inventory/pilot/group_vars/infrastructure/vault.yml`, затем повторите `edit`. Если вы ожидали получить ранее зашифрованный Vault с рабочими секретами, сначала проверьте путь и наличие резервной копии. Шаблон содержит только пустые поля. Пароль шифрования вводится в приглашении Vault.

| Раздел верхнего уровня | Обязательные поля | Что поместить |
|---|---|---|
| `vault_infra_pg` | `postgres`, `ks_app`, `ks_migrator` | Пароли администратора PostgreSQL, приложения и роли миграций соответственно |
| `vault_infra_rmq` | `ks_admin`, `ks_collector`, `ks_snapshot_worker`, `ks_audit_api`, `ks_audit_worker` | Отдельный пароль каждой учётной записи RabbitMQ |
| `vault_infra_tls` | `ca`, `postgresql.cert`, `postgresql.key`, `rabbitmq.cert`, `rabbitmq.key` | Публичный сертификат CA и две серверные пары сертификат/ключ. В YAML `postgresql` и `rabbitmq` — вложенные словари. |

Все восемь паролей должны быть уникальными, длиной 32–128 символов из `A–Z a–z 0–9 _ -`. Один вызов `openssl rand -hex 24` генерирует пароль из 48 допустимых символов. Для PEM используйте YAML-блок `|` и вставляйте все строки с одинаковым отступом, включая границы BEGIN и END. Точные имена и вложенность приведены в [шаблоне Vault](../infra/ansible/inventory/pilot/group_vars/infrastructure/vault.yml.example).

Настройте редактор Vault без незашифрованных swap/backup-файлов. Храните резервные копии Vault и PKI отдельно от VM. В контейнере bootstrap-файлы доступны только для чтения. Compose secrets в этом режиме являются файлами на хосте. Защита диска и доступ root остаются ответственностью владельца.

### Preflight и запуск сервисов

```bash
ansible-playbook -i inventory/pilot/hosts.yml playbooks/infrastructure.yml --ask-vault-pass --tags preflight
ansible-playbook playbooks/infrastructure.yml --ask-vault-pass
ansible-playbook playbooks/infrastructure_verify.yml --ask-vault-pass
```

Второй шаг устанавливает Docker, собирает образы **на infra-01**, создаёт volumes и запускает сервисы. Выполняйте его в согласованное окно. Используйте полный запуск при первой установке. Теги `common` и `docker` подготавливают хост. `postgresql,rabbitmq` готовят оба context и TLS. `compose` требует подготовленные файлы, `configure` — готовые контейнеры. `pg_configure` и `rmq_configure` настраивают один сервис. `verify` проверяет готовое окружение. Отдельный verify выполняется без проверки доступности внешних репозиториев.

## Проверка доступа и приёмка

На рабочей станции подставьте адреса и пользователя из inventory. Пример использует три незанятых локальных порта.

```bash
ssh -NT -o StrictHostKeyChecking=yes -o ExitOnForwardFailure=yes \
  -L 127.0.0.1:15432:127.0.0.1:5432 \
  -L "127.0.0.1:15671:${INFRA_PRIVATE_IP}:5671" \
  -L 127.0.0.1:25672:127.0.0.1:15672 "${SSH_USER}@${INFRA_SSH_HOST}"
```

В другом терминале WSL выполните следующую команду с паролем через интерактивный prompt. Для AMQP укажите локальный порт 15671, vhost /kubesentinel, TLS hostname из сертификата и CA. Management открывается на `http://127.0.0.1:25672`. Для Collector требуется только его собственная учётная запись и публичный CA.

```bash
psql "host=$INFRA_PRIVATE_IP hostaddr=127.0.0.1 port=15432 dbname=kubesentinel user=ks_app sslmode=verify-full sslrootcert=$CA_FILE" -W \
  -c "SELECT current_user, extversion FROM pg_extension WHERE extname='vector'"
```

Для приёмки на VM в root-shell из `/opt/kubesentinel/infrastructure` используйте `docker compose ps`, `docker stats --no-stream`, `df -h`, `docker system df`, `docker compose exec -T rabbitmq rabbitmq-diagnostics status`, `docker compose exec -T rabbitmq rabbitmqctl list_queues -p /kubesentinel name messages_ready messages_unacknowledged`. Активные подключения к PG видны через `docker compose exec -T -u postgres postgresql psql -d kubesentinel -c 'SELECT state,count(*) FROM pg_stat_activity GROUP BY state'`. Проверка verify читает фактические настройки через docker inspect, состояние служб, версию, пороги памяти/диска, права и pgvector.

Повторите полный playbook с тем же Vault. Ожидается `changed=0`; сравните container IDs, StartedAt, имя и метки обоих volumes, версии образов до и после. Сборка привязана к digest и содержимому context. Смена серверного конфига создаёт новый образ только соответствующего сервиса. При смене TLS сначала валидируется отдельный каталог, затем Compose обновляет привязку конкретного контейнера. Защитные записи в `state/` предотвращают создание пустого volume взамен пропавшего. При ошибке ownership остановитесь и сопоставьте записи с бэкапом и фактическими Docker mounts.

Отдельно согласуйте следующие испытания:

1. Сначала обычный smoke. Будут установлены клиент Pika, созданы временная таблица pgvector и уникальный vhost. Проверяются TLS, порядок расстояний cosine/L2/inner product, HNSW/IVFFlat, durable queue, persistent publish, confirm, nack в DLQ и consumer ack.
2. В окно простоя включите `infra_restart_smoke=true`. Тест создаёт уникальную обычную таблицу для проверки после перезапуска PostgreSQL и проверяет подтверждённое сообщение после перезапуска RabbitMQ. Оба сервиса перезапускаются последовательно. Сохранность при перезагрузке VM и восстановление из бэкапа проверяются отдельно.
3. Для межсредовой проверки владелец создаёт одноразовый Namespace и Pod, размещённый на worker. Передайте в него публичный CA, затем проверьте TLS к private IP:5671 с верификацией SAN. Для проверки AMQP используйте краткоживущий Secret из защищённого файла, права Collector и тестовый маршрут в отдельном vhost. Удалите только созданный Namespace. В RabbitMQ сверяйте peer_host с private IP worker. Повторите SQL и AMQP через SSH из WSL. С независимого внешнего адреса проверьте невозможность прямых TCP-соединений на публичный IP по 5432, 5671, 5672 и 15672. Совместите результат с проверкой SG и `docker inspect`.
4. Если smoke прерван, журнал показывает имя `ks_smoke_<uuid>`. Проверьте существование именно этого vhost и `app.<имя>`, прежде чем согласовать их адресное удаление.

```bash
ansible-playbook playbooks/infrastructure_smoke_test.yml --ask-vault-pass -e infra_smoke_approved=true
# Только в отдельное окно с разрешением на два перезапуска
ansible-playbook playbooks/infrastructure_smoke_test.yml --ask-vault-pass \
  -e infra_smoke_approved=true -e infra_restart_smoke=true
```

## Резервное копирование и восстановление

**PostgreSQL.** В root-shell на infra-01 запустите `/opt/kubesentinel/infrastructure/bin/backup.sh kubesentinel`. Скрипт сохраняет custom-format pg_dump с описанием создания БД, globals без паролей, оглавление pg_restore и SHA256SUMS. Каталог уникален, режим доступа ограничивает umask 077. Только успешный запуск создаёт файл COMPLETE. Сохраните его содержимое в отдельном зашифрованном хранилище вместе с независимо защищённым Vault и PKI. Снимки разных баз и globals не образуют общую транзакцию. Согласуйте окно для изменений ролей.

Восстановление репетируют на **изолированном пустом PostgreSQL 17.12 с установленным pgvector 1.0.0**, без сети приложений и без уже созданной kubesentinel. Команды ниже запускаются с валидным локальным подключением суперпользователя к этому экземпляру. Сверьте целевой host, порт, system identifier и каталог данных до начала. Из backup-каталога:

```bash
test -f COMPLETE && sha256sum -c SHA256SUMS
pg_restore --list database.dump >/dev/null
# Штатный bootstrap уже создал postgres. Сохраните остальные атрибуты и GRANT.
sed '/^CREATE ROLE postgres;$/d' globals.sql > restore-globals.sql
psql -X --set ON_ERROR_STOP=on --dbname=postgres --file=restore-globals.sql
pg_restore --exit-on-error --create --dbname=postgres database.dump
```

Если в globals есть другие существующие роли или tablespaces, сопоставьте их с владельцем до восстановления. Пароли отсутствуют в globals: безопасно задайте их из Vault, проверьте административный вход и запустите сверку прав в изолированном окружении. Сравните владельцев, ACL, количества записей/контрольные запросы, версию vector и тест ближайшего соседа с эталоном. Проверка оглавления и контрольных сумм подтверждает читаемость и целостность файла. Пригодность к восстановлению подтверждает restore drill. [PostgreSQL backup](https://www.postgresql.org/docs/17/backup-dump.html)

**RabbitMQ.** Для экспорта definitions из root-shell в каталоге проекта используйте уникальный защищённый каталог и JSON stdout. Экспорт включает salted password hashes. Ограничьте доступ, шифруйте off-host copy. Definitions восстанавливают пользователей, права и топологию. Сообщения хранятся в data volume.

```bash
umask 077
backup=$(mktemp -d "$PWD/backups/rmq-XXXXXXXX")
curl --noproxy localhost,127.0.0.1 --fail --silent --show-error --user ks_admin \
  --output "$backup/definitions.json" http://127.0.0.1:15672/api/definitions
python3 -m json.tool "$backup/definitions.json" >/dev/null
(cd "$backup" && sha256sum definitions.json > SHA256SUMS)
```

Для импорта на **изолированный брокер** того же релиза скопируйте файл в доступный пользователю rabbitmq закрытый путь внутри этого контейнера и запустите `rabbitmqctl import_definitions <path>`. Сверьте vhosts, users, permissions, bindings и policies. Для сохранения сообщений выделите окно, остановите publishers и consumers, дождитесь confirms/acks, экспортируйте definitions, выполните `docker compose stop rabbitmq` и проверьте остановку процесса. Архивируйте полный mountpoint из `docker volume inspect` для rabbitmq_data с владельцами, правами и скрытым `.erlang.cookie`. Ограничьте архив правами root. После копии запустите только rabbitmq и проверьте alarms и прикладные подключения. Холодный архив восстанавливают в пустой изолированный volume при остановленном брокере, с исходным владельцем и режимами, тем же релизом и тем же именем `rabbit@rabbitmq`. Проверьте контрольное persistent message через consumer ack. При переносе самого Compose-проекта сохраните или согласованно восстановите метки владельца volumes и `state/`. [RabbitMQ backup](https://www.rabbitmq.com/docs/backup)

Оба volumes находятся на одном диске с VM. Оператор согласует RPO/RTO, шифрование, место хранения, сроки и ответственного; рабочий ориентир для обсуждения — 7 ежедневных и 4 еженедельных копии с ежемесячным restore drill. Автоматизация расписания и удаления копий в Pilot отсутствует.

## Ротация и обновление

1. Сохраните резервную копию и проверьте работу административного входа. Через `ansible-vault edit` измените нужные поля. Для ротации текущего admin добавьте в зашифрованный файл `vault_infra_pg_previous_admin` или `vault_infra_rmq_previous_admin`. Проведите ротацию в согласованное окно и согласуйте переключение клиентов.
2. Запустите полный playbook с `-e infra_rotate_credentials=true`. На существующем volume пароли меняются через SQL и Management API. Отдельно проверьте новые подключения от имени сервиса и отказ старому паролю. Удалите previous_admin из Vault и повторите обычный verify. Сверка паролей читает salted verifiers только в памяти процесса с административными правами.
3. Для замены leaf/CA сначала распространите клиентам согласованную цепочку доверия. Обновите PEM в Vault, выполните полный запуск, проверьте SAN и TLS от клиентов. Старые каталоги TLS могут содержать прежние ключи, учтите их в политике хранения и подтверждённой процедуре вывода ключей из обращения.
4. Обновления образов проводите через PR с обновлением согласованной версии, digest и ожидаемого результата verify. Проверяйте release notes, резервную копию и восстановление на точной версии до изменения данных. У PostgreSQL major upgrade, SQL `ALTER EXTENSION vector UPDATE`, изменение названия БД, Rabbit node name, переходы версий и feature flags требуют отдельных планов. Роль docker_engine останавливается при расхождении установленного runtime с pin; для обновления проведите согласованное обслуживание пакетов. При несовместимых on-disk данных rollback образа опасен, используйте проверенное восстановление.

## Диагностика и локальная проверка

| Признак | Как локализовать |
|---|---|
| Preflight остановился | Проверьте hostname, факты Debian/amd64, RAM ≥3500 MiB, 2 vCPU, ≥6 GiB свободного места на проверяемых FS, наличие портов и другие Docker projects. Разберите конфликт до повторного запуска. |
| TLS отказ | Проверьте срок, EKU, SAN, цепочку, пару cert/key, часы хоста и права чтения GID 999. `openssl verify -purpose sslserver -verify_ip "$INFRA_PRIVATE_IP" -CAfile ca.crt server.crt`. |
| Healthcheck завис | Проверьте `docker compose ps`, журналы конкретного сервиса за короткий интервал, права на volume/секреты и фактический свободный диск. При передаче логов удалите чувствительные данные. |
| `vault_infra_pg is undefined` или `Missing top-level Vault variables` | Проверьте путь к inventory и три словаря верхнего уровня. Preflight один раз перечисляет отсутствующие имена, затем при наличии всех разделов проверяет значения с `no_log`. Исправьте файл через Vault и повторите только preflight. |
| Credential drift / no_log | Проверьте правильность выбранного Vault, подключения admin и истории ротации. При частичном успехе повторите тот же согласованный запуск. Сохраняйте no_log и защиту от diff. |
| Memory/disk alarm | Сверьте `docker stats`, `rabbitmq-diagnostics status`, размеры очередей, объём дампов, Docker logs и размер PG. Приостановите publishers и разберите удержание данных. |
| Не проходит Pod → RabbitMQ | Сверьте private IP, TLS SAN, SG 5671 с /32 узлов, Calico SNAT, RabbitMQ permissions и routing key. Внешняя неудача TCP сама по себе не доказывает корректность SG. |

Автономные проверки из `infra/ansible` используют синтетический inventory и временный каталог. Они не требуют облачных credentials. Для Compose можно использовать проверенный standalone CLI версии 5.8.1 или `docker compose` того же релиза.

```bash
work=$(mktemp -d)
python scripts/generate_inventory.py tests/fixtures/terraform-output.json "$work/hosts.yml"
python -m unittest discover -s tests
ansible-inventory -i "$work/hosts.yml" --graph
for play in playbooks/infrastructure*.yml; do
  ansible-playbook -i "$work/hosts.yml" "$play" --syntax-check || break
done
ansible-playbook -i localhost, tests/render_infrastructure.yml -e "output_dir=$work"
docker compose -f "$work/compose.yaml" config --quiet
```

Следующий этап после разрешения владельца — изолированный amd64-хост с синтетическим Vault и собственным PKI, первая сборка, сканирование images, два запуска playbook, smoke, persistence и восстановление на отдельном пустом хранилище. Применение на рабочий bastion проводится после проверки firewall и согласования окна. [Compose](https://docs.docker.com/compose/) · [Docker на Debian](https://docs.docker.com/engine/install/debian/) · [Ansible Vault](https://docs.ansible.com/projects/ansible/latest/vault_guide/index.html)

## Результат разработки и границы проверки

В ветке `feature/infra` подготовлены два Dockerfile, три playbook, шесть ролей, Vault example, синтетический рендер, unit-тесты и инструкции по эксплуатации. Task ID для блока не указан.

| Статус | Проверка |
|---|---|
| PASS | 27 автономных unit-тестов Ansible-части, включая 8 тестов инфраструктурных сервисов. Проверены повторная обработка volumes, пропажа диска, чужое хранилище, переименование проекта, сравнение паролей, read-only API, сохранение DLX и идентификатор образа. |
| PASS | Генерация inventory из fixture, inventory --list и --graph, синтаксис трёх playbook. Выбор хостов дал только infra-01. |
| PASS | yamllint, ansible-lint, Hadolint для обоих Dockerfile, ShellCheck и bash -n для backup.sh. |
| PASS | Ansible отрендерил шаблон на localhost с синтетическими параметрами. Официальный Compose 5.8.1 принял YAML через config --quiet. |
| PASS | Проверка Vault на localhost с тремя синтетическими входами. При отсутствии всех разделов указаны три имени, при отсутствии только `vault_infra_pg` указано одно, заполненный пример прошёл обе проверки. |
| PASS | Поиск характерных маркеров ключей, токенов и connection strings в изменённых исходниках. Пример Vault содержит пустые значения. |
| NOT RUN | Сборка и CVE-сканирование конечных образов, запуск сервисов, фактические SQL/AMQP-соединения, внешний сетевой тест, нагрузка, повторное развёртывание, восстановление и smoke с перезапуском. Эти действия входят в интеграционную приёмку. |

При первом preflight владельца на `infra-01` прошли SSH, проверка ресурсов и доступ к репозиторию Docker и registry. Запуск остановился на отсутствующей переменной `vault_infra_pg`. Для подтверждения готовности требуется повторный preflight с заполненным Vault.

Независимое ревью обнаружило различие между HTTP API users и definitions в RabbitMQ 4.4.1: salted password hash доступен в привилегированном definitions export. Исправлены проверка учётных записей, порядок подключения DLX, обработка повторного запуска, выбор задач по тегам, привязка volumes к имени проекта и проверка TLS до активации. Проверки на реальной VM остаются у владельца. [Контракт definitions в RabbitMQ 4.4.1](https://github.com/rabbitmq/rabbitmq-server/blob/v4.4.1/deps/rabbit/src/rabbit_definitions.erl#L1101-L1109)
