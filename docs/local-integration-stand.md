# Локальный интеграционный стенд Kube-Advisor

Стенд проверяет путь диагностического задания от FastAPI до сохранённого отчёта на настоящих PostgreSQL и RabbitMQ. Его запускают из Bash в WSL2 Ubuntu 24.04. Снимок синтетический, вывод формирует штатная диагностика DEMO по правилам. Для этого сценария достаточно CPU.

## Где взять рабочую копию

Исходный worktree на Mac — `/Users/freemax0602/Work/Project/kube-advisor-diagnostic-mvp`, ветка `feature/diagnostic-mvp`. Файлы трёх этапов оставлены на диске для ревью. Одно переключение ветки в другом клоне их не перенесёт. Ниже `~/src/kube-advisor-integration` — выбранный каталог для новой копии в WSL. Команда `pwd -P` в этом каталоге покажет его абсолютный путь.

При первом переносе этот блок **на Mac** собирает архив исходников, необходимых стенду, с локальными изменениями. В выборку входят исходники пилота, тесты, миграция, шаблоны конфигурации и документы трёх этапов. Git-фильтр исключает виртуальное окружение, сгенерированные пароли и ключи. Архив пригоден для запуска без метаданных worktree.

```bash
cd /Users/freemax0602/Work/Project/kube-advisor-diagnostic-mvp
bundle_dir=$(mktemp -d)
git ls-files --cached --others --exclude-standard -z -- \
  .env.example Makefile pyproject.toml src/kube_advisor migrations tests deploy/integration \
  ':(top,glob)docs/*.md' docs/contracts/audit-request.md \
  | COPYFILE_DISABLE=1 tar -czf "$bundle_dir/kube-advisor-stand.tar.gz" --null -T -
printf '%s\n' "$bundle_dir/kube-advisor-stand.tar.gz"
```

Перенесите архив на Windows обычным для вас способом. Если он уже доступен в WSL, распакуйте в свободный каталог Linux-файловой системы. Например, путь к архиву в Downloads выглядит как `/mnt/c/Users/<имя>/Downloads/kube-advisor-stand.tar.gz`. Все дальнейшие команды предназначены для **Bash в WSL**.

```bash
read -r -e -p 'Путь WSL к архиву: ' bundle
checkout="$HOME/src/kube-advisor-integration"
mkdir -p "$HOME/src"
mkdir "$checkout" && tar -xzf "$bundle" -C "$checkout"
cd "$checkout"
pwd -P
test -f deploy/integration/compose.yaml && test -f tests/integration/test_local_stand.py
```

Если полная копия уже доступна в WSL, перейдите в её корень с `Makefile` и пропустите перенос.

## Требования и установка

На Windows должен работать Docker Desktop с Linux containers, WSL 2 engine и включённой WSL Integration для Ubuntu 24.04. Также подходит Docker Engine, установленный в самой Ubuntu. Управляющему скрипту нужен доступ от обычного пользователя к локальному `/var/run/docker.sock` и Compose с поддержкой `up --wait`. Для первой установки нужны доступ к реестру образов и Python-пакетам либо их локальные копии. [Docker Desktop и WSL](https://docs.docker.com/desktop/features/wsl/) · [Docker Engine для Ubuntu](https://docs.docker.com/engine/install/ubuntu/)

```bash
sudo apt-get update
sudo apt-get install -y python3.12 python3.12-venv make openssl ca-certificates
wsl.exe -l -v
test -S /var/run/docker.sock
docker --host unix:///var/run/docker.sock version
docker compose version
docker compose up --help | grep -- --wait
```

Из корня проекта создайте отдельное окружение в свободном каталоге. Extra `test` устанавливает pytest, httpx, aio-pika и psycopg с бинарным драйвером вместе с базовыми зависимостями приложения.

```bash
mkdir -p "$HOME/.venvs"
python3.12 -m venv "$HOME/.venvs/kube-advisor-stand"
source "$HOME/.venvs/kube-advisor-stand/bin/activate"
python -m pip install -e '.[test]'
cp -n deploy/integration/.env.integration.example deploy/integration/.env.integration
```

## Запуск и приёмка

Выполняйте команды по очереди из того же терминала. При ошибке смотрите логи до остановки.

```bash
make integration-up
make integration-init
make integration-check
make integration-test
make integration-logs
make integration-down
```

| Команда | Ожидаемое поведение |
|---|---|
| `integration-up` | Создаёт локальные сертификаты и пароли при первом запуске, запускает Compose, ждёт healthcheck обоих контейнеров до 180 с и сверяет опубликованные порты. |
| `integration-init` | Создаёт SQL-ресурсы и RabbitMQ-топологию, проверяет результат и печатает `integration-init: OK`. Повторный запуск использует тот же материал и сохраняет имеющиеся задания. |
| `integration-check` | Проверяет TLS, идентичность БД, версию pgvector, контрольную запись, права AMQP-ролей, exchanges, bindings, политики и состояние очередей. Ожидается `integration-check: OK`. |
| `integration-test` | Ожидаются `3 passed` и `integration-test: OK`. Из трёх тестов один проверяет отклонение неподходящей конфигурации без подключения. Два других обмениваются данными с настоящими сервисами. |
| `integration-logs` | Последние 100 строк логов сервисов через Compose. Пароли для запуска передаются отдельно от конфигурации Compose. |
| `integration-down` | Удаляет контейнеры стенда и его сеть. Оба named volumes и каталог `.runtime/` сохраняются. |

Для проверки сохранности после остановки выполните `make integration-up`, затем **без init** — `make integration-check`. Проверка должна найти прежнюю контрольную запись и топологию. Повторный `make integration-test` использует новые UUID. После приёмки выполните `make integration-down` и `deactivate`.

## Архитектура и порты

```mermaid
flowchart LR
    Client["pytest / httpx"] -->|POST и GET через ASGI| API["FastAPI в процессе теста"]
    API -->|снимок и запрос| DB[("PostgreSQL 19 + pgvector")]
    API -->|AMQPS, publisher confirm| MQ["RabbitMQ Management"]
    MQ -->|доставка| Worker["Consumer в отдельном процессе WSL"]
    Worker -->|диагностика DEMO, запись отчёта| DB
    Worker -->|ack после записи| MQ
    DB -->|чтение по UUID| API
    MQ -->|nack без requeue| DLQ["audit.requests.dlq"]
```

Compose-проект — `kube-advisor-integration`. Оба контейнера используют отдельную bridge-сеть `kube-advisor-integration_integration`. Образы зафиксированы по тегу и digest в `deploy/integration/compose.yaml`.

| Сервис | Образ | Порт WSL → контейнер | Named volume |
|---|---|---|---|
| PostgreSQL | `pgvector/pgvector:1.0.0-pg19` | `127.0.0.1:15433 → 5432`, SQL поверх TLS | `kube-advisor-integration_pg19` |
| RabbitMQ | `rabbitmq:4.4.1-management` | `127.0.0.1:15671 → 5671`, AMQPS | `kube-advisor-integration_broker` |
| RabbitMQ Management того же контейнера | тот же образ | `127.0.0.1:15673 → 15671`, HTTPS | тот же том брокера |

В PostgreSQL том монтируется в `/var/lib/postgresql`, а `PGDATA=/var/lib/postgresql/19/docker`. У RabbitMQ задано постоянное имя узла `rabbit@rabbitmq`. [Структура каталогов образа PostgreSQL](https://hub.docker.com/_/postgres) · [Образ RabbitMQ](https://hub.docker.com/_/rabbitmq)

### Конфигурация и изоляция

В `deploy/integration/.env.integration` задаются только `IT_PG_PORT`, `IT_AMQPS_PORT`, `IT_MANAGEMENT_PORT`. Значения — три разных целых числа от 1024 до 65535. Порт действующей БД разработки `15432` зарезервирован и отклоняется для любой переменной. Если отдельный файл отсутствует, используется `.env.integration.example`.

Перед запуском Compose скрипт сверяет метки контейнеров проекта, его сети и именованных томов с локальным идентификатором экземпляра. Перед тестом он проверяет адреса привязки, точные имена БД и vhost, идентификатор кластера PostgreSQL, а также отсутствие активных consumers, готовых и неподтверждённых сообщений в обеих очередях. Файловая блокировка исключает одновременные команды стенда. Учётные данные предоставляются pytest и дочернему процессу через окружение. Для теста скрипт формирует следующие переменные сам.

| Переменная | Назначение |
|---|---|
| `KUBE_ADVISOR_TEST_JOB_DSN` | DSN для `stand_job` с `sslmode=verify-full`, локальным CA и loopback-адресом. |
| `KUBE_ADVISOR_TEST_PRODUCER_URL`, `KUBE_ADVISOR_TEST_CONSUMER_URL` | Раздельные AMQPS URL пользователей `stand_producer` и `stand_consumer` в `diagnostic-test-local`. |
| `KUBE_ADVISOR_TEST_AMQP_CA` | Путь к локальному открытому сертификату CA. |
| `KUBE_ADVISOR_STAND_INSTANCE` | Идентификатор конкретного экземпляра для проверки назначения. |

PostgreSQL и RabbitMQ получают разные серверные ключи и сертификаты с SAN для loopback. Оба клиента проверяют цепочку и имя сервера. Закрытый ключ CA используется только при генерации. Комплект `deploy/integration/.runtime/` содержит локальные учётные данные и ключи сервисов, привязан к томам и исключён из Git. Для восстановления сохраняйте его отдельно с ограниченным доступом. Команды стенда не выводят DSN и пароли.

### PostgreSQL и RabbitMQ

- В БД `kube_advisor_test` владелец `stand_owner` создаёт расширение `vector` и схему `app`. Для отсутствующей таблицы применяется исходная миграция. Её первичный ключ `request_id` создаёт индекс, используемый всеми запросами журнала по UUID. Роль `stand_job` получает CONNECT, USAGE, SELECT, INSERT и UPDATE только столбцов `state`, `attempts`, `report`. [Миграция журнала](../migrations/001_diagnostic_jobs.sql)
- Контрольное задание `00000000-0000-4000-8000-000000000003` содержит синтетический снимок и готовый отчёт для `default/web-ready`. Повторная инициализация оставляет строку на месте. Для сценария по правилам достаточно журнала и встроенного DEMO-снимка.
- В vhost `diagnostic-test-local` direct exchange `audit.requests.exchange` связан с очередью `audit.requests` по одноимённому routing key. Политика основной очереди направляет отклонённые сообщения через `audit.requests.dlx` в `audit.requests.dlq`. Обе очереди durable, типа classic, с лимитом 64 MiB и `reject-publish`. Администратор `stand_admin` импортирует определения по HTTPS. Producer имеет право публикации, Consumer — чтения очереди заданий и тестовой DLQ. [Определения стенда](../deploy/integration/topology.json)
- Приложение управляет повторными попытками. Producer допускает до трёх попыток публикации с confirm. Consumer с `prefetch=1` хранит счётчик попыток анализа в PostgreSQL, делает nack с requeue при временном сбое и завершает задание после третьей ошибки. Повторная доставка завершённого задания подтверждается без повторного анализа. [Контракт и обработка ошибок](rabbitmq.md)

### Что доказывает сквозной тест

Клиент генерирует UUID перед POST по контракту идемпотентности. FastAPI возвращает HTTP 202 и тот же UUID. Тест читает сохранённые запрос и снимок из PostgreSQL и пассивно проверяет в RabbitMQ одно готовое сообщение до запуска Worker. Далее он запускает `python -m kube_advisor consumer`, опрашивает GET по UUID и сверяет объект, snapshot ID, correlation ID, одну попытку и отчёт DEMO. После SIGTERM тест ждёт штатный выход Consumer. Финальная проверка требует нулевых ready/unacked и отсутствия подписчиков после закрытия канала. Второй сценарий отдельно проверяет дубликат и доставку неизвестного UUID в DLQ. HTTP-запросы проходят через реальные маршруты FastAPI с ASGI transport внутри процесса. Запуск Uvicorn по TCP и инференс на GPU остаются отдельными проверками. [Сквозной тест](../tests/integration/test_local_stand.py) · [Проверка дубликатов и DLQ](../tests/integration/test_rabbitmq_postgres.py)

## Troubleshooting

| Признак | Действие |
|---|---|
| Ошибка сокета Docker либо `Run the stand in WSL2` | Проверьте дистрибутив через `wsl.exe -l -v`, режим Linux containers, WSL Integration и доступ своего пользователя к `/var/run/docker.sock`. |
| Порт занят | Посмотрите `ss -ltn`. Выберите свободный порт в `.env.integration` и повторите `integration-up`, затем `integration-init`. |
| `Ownership mismatch`, неполный или повреждённый `.runtime` | Проверьте каталог рабочей копии. Восстановите исходный комплект этого стенда из своей резервной копии. При отсутствии комплекта сохраните тома для ручного разбора. |
| Ошибка healthcheck, импорта определений или TLS | Выполните `make integration-logs`. Проверьте время WSL, порты и соответствие `.runtime` выбранным томам. Срок действия листового сертификата можно посмотреть через `openssl x509 -in deploy/integration/.runtime/rabbitmq/server.crt -noout -dates`. Для истёкших сертификатов потребуется отдельное обслуживание. После устранения причины повторите `integration-up` и `integration-init`. |
| `Expected two empty queues without consumers` | Проверьте в Management UI vhost `diagnostic-test-local`, очередь и DLQ. Завершите оставшийся тестовый Consumer и разберите сообщения. Стенд сохраняет их для диагностики. |
| Нужно открыть Management UI | При портах по умолчанию адрес — `https://127.0.0.1:15673`. Локальный CA расположен в `.runtime/ca.crt`, данные `stand_admin` — в `.runtime/rabbitmq/password` относительно `deploy/integration`. Для HTTPS-проверки из WSL используйте `curl --cacert deploy/integration/.runtime/ca.crt --user stand_admin https://127.0.0.1:15673/api/overview`; curl запросит пароль в терминале. |
| Обычный pytest пропустил два теста | Запустите `make integration-test` после `integration-init`. Target включает opt-in и передаёт проверенное окружение. |
| `Another stand command is running` | Дождитесь окончания текущей операции в другом терминале, затем повторите команду. |

## Статус при передаче

На Mac локальный набор под Python 3.12.16 дал **77 passed, 2 skipped**. Два пропуска — сценарии с настоящими PostgreSQL и RabbitMQ. Было одно предупреждение Starlette об устаревающем API AnyIO. Ruff проверил код и форматирование. YAML стенда прошёл проверку по JSON Schema Compose Specification с подставленными тестовыми портами. Проверена локальная генерация и верификация цепочки сертификатов. Контейнеры на Mac не запускались. Первая проверка двух контейнеров, реального обмена, DLQ и сохранности данных после перезапуска предстоит в WSL.
