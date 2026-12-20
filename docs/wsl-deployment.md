# Запуск в WSL2 Ubuntu 24.04

Команды рассчитаны на Windows 11, WSL2 Ubuntu 24.04, Python 3.12, 32 GB RAM и одну RTX 3060 12 GB. Выполняйте их из корня рабочей копии **с изменениями этапа 4**. Для существующего стека CUDA начните с единой последовательности REPLAY. Она использует текущую ML-среду без установки в неё пакетов. [Запуск и приёмка ML](ml-runtime.md)

## Лёгкое окружение и автономная проверка

Используйте новый свободный путь .venv-stage2. Для venv системный Python должен поддерживать модуль venv.

```bash
python3.12 --version
python3.12 -m venv .venv-stage2
source .venv-stage2/bin/activate
python -m pip install -e '.[test]'
python -m pip check
python -m kube_advisor doctor
python -m pytest -q
python -m kube_advisor tui --demo
```

Для DEMO без тестов достаточно `python -m pip install -e .`. Нажмите A на первом nginx Pod, проверьте сообщение registry и гипотезу. Затем Esc, выберите одноимённый Pod в staging. У него причина загрузки неизвестна. Q завершает TUI.

```bash
python -m kube_advisor diagnose pod nginx-deployment-75c4d6 -n default --demo --output json
python -m uvicorn --factory kube_advisor.api:demo_app --host 127.0.0.1 --port 8000
```

В браузере откройте http://127.0.0.1:8000/ для выбора Pod и /docs для OpenAPI. Проверка /health сообщает режим. /ready в DEMO проверяет доступность фикстуры, в LIVE читает настроенный источник.

## Профили и параметры

| Компонент | Установка | Что требуется при запуске |
|---|---|---|
| CLI, TUI, базовый API | `python -m pip install -e .` | DEMO, REPLAY или явно выбранный LIVE |
| Collector | `python -m pip install -e '.[cluster]'` | Разрешённый context и права list |
| API заданий, Consumer | `python -m pip install -e '.[messaging]'` | AMQPS, PostgreSQL с таблицей и нужными правами |
| Consumer/CLI с ML | Исходники через PYTHONPATH в проверенной среде или отдельный venv по инструкции ML | Профиль rag-wsl для torch 2.15.0+cu132, Transformers 5.27.1 и Sentence Transformers 6.3.0 |
| Тесты | `python -m pip install -e '.[test]'` | Синтетические объекты; два сценария реальных сервисов требуют явного запуска |

Файл .env.example перечисляет имена параметров. Передайте значения через окружение процесса из принятого у вас хранилища. Запускайте API и Consumer в отдельных терминалах с разными AMQP учётными данными. CLI не загружает файл .env автоматически.

| Переменная | Назначение |
|---|---|
| KUBE_ADVISOR_CONTEXT / KUBE_ADVISOR_NAMESPACE | Конкретный context и namespace для LIVE API и Kubernetes probe; namespace по умолчанию default. CLI и TUI принимают их флагами. |
| KUBE_ADVISOR_AMQP_URL | AMQPS URL с хостом из сертификата и percent-encoded vhost; для vhost /kubesentinel путь URL — /%2Fkubesentinel. Query-параметры запрещены. |
| KUBE_ADVISOR_AMQP_CA | Путь к публичному CA при частной цепочке доверия. При пустом значении используется системное доверие. |
| KUBE_ADVISOR_JOB_DSN | DSN PostgreSQL для app.diagnostic_jobs. Укажите имя БД, роль, проверяемый хост и sslmode=verify-full. |
| KUBE_ADVISOR_RAG_DSN | Отдельный read-only DSN к rag.documents и rag.chunks с pgvector. |
| HF_HUB_CACHE / HF_HOME | Локальный Hugging Face cache. Doctor проверяет наличие файлов main и перечисленных шардов. |

## LIVE и очередь

Перед запуском оператор проверяет доступный маршрут, доверенный CA, RBAC и совместимый индекс. Для Pilot Kubernetes нужны list на pods/events в namespace и list на nodes в кластере. Отказ по одному типу даст неполный снимок. После выбора разрешённого context доступны следующие команды.

```bash
python -m pip install -e '.[cluster,messaging]'
python -m kube_advisor tui --context "$KUBE_ADVISOR_CONTEXT" -n "$KUBE_ADVISOR_NAMESPACE"
python -m kube_advisor diagnose pod "$POD_NAME" --context "$KUBE_ADVISOR_CONTEXT" -n "$KUBE_ADVISOR_NAMESPACE"
python -m uvicorn --factory kube_advisor.job_api:live_app --host 127.0.0.1 --port 8000
```

POD_NAME — имя существующего Pod. Для очереди требуется ручная подготовка таблицы app.diagnostic_jobs по migrations/001_diagnostic_jobs.sql и топологии из [описания RabbitMQ](rabbitmq.md). В тестовой среде используйте отдельный vhost и БД. Runtime не применяет SQL-файл.

В первом терминале запустите API заданий. Для проверки очереди с синтетическим снимком замените queued_live_app на queued_demo_app. Такая конфигурация обращается к брокеру и журналу, когда клиент ставит задание.

```bash
python -m uvicorn --factory kube_advisor.job_api:queued_live_app --host 127.0.0.1 --port 8000
```

Во втором терминале с окружением роли Consumer запустите один процесс.

```bash
python -m kube_advisor consumer
```

В третьем терминале поставьте задание и запросите результат. Пример ниже использует Pod из queued_demo_app. Для LIVE укажите фактический namespace и имя. При 503 сохраните UUID и повторите POST с тем же телом.

```bash
audit_id="$(python -c 'from uuid import uuid4; print(uuid4())')"
curl -sS --json "{\"request_id\":\"$audit_id\",\"target\":{\"namespace\":\"default\",\"name\":\"web-ready\"}}" \
  http://127.0.0.1:8000/api/v1/jobs
curl -sS "http://127.0.0.1:8000/api/v1/jobs/$audit_id"
```

## GPU и завершение

На Windows требуется драйвер NVIDIA с поддержкой WSL. Для выбора сборки PyTorch учитывайте совместимость драйвера и GPU. Сохраните установленную CUDA-сборку. Для REPLAY и проверки модели используйте отдельный порядок запуска с локальным кешем. [ML runtime](ml-runtime.md) [CUDA в WSL](https://learn.microsoft.com/en-us/windows/ai/directml/gpu-cuda-in-wsl) · [Установка PyTorch](https://pytorch.org/get-started/locally/)

```bash
# В подготовленном окружении с ML и messaging, при включении очередного LIVE режима
python -m kube_advisor doctor
python -m kube_advisor consumer --rag
```

Для прямого анализа одного Pod доступны параметры `--rag --top-k 1` в REPLAY и LIVE CLI/TUI. Запускайте один процесс генерации на физическую GPU. Doctor показывает cuda, bf16, VRAM в GiB и cached_main. Если модели нет локально, inference сообщает об ограничении. DEMO остаётся на правилах.

Для штатного завершения прекратите постановку новых заданий, завершите API через Ctrl+C, дождитесь обработки нужных queued/running и отправьте Consumer Ctrl+C или SIGTERM. Consumer завершает активную доставку. Оставшиеся persistent messages обрабатываются при следующем запуске. В TUI нажмите Q, затем завершите shell-окружение командой `deactivate`.

## Troubleshooting

| Наблюдение | Что проверить |
|---|---|
| doctor вернул 1 | Версию Python, основные зависимости, поля со статусом invalid и явно запрошенные connections. Неустановленные опциональные ML-пакеты допустимы для DEMO. |
| В doctor connections пуст | Это стандартная автономная проверка. Только после разрешения оператора используйте соответствующий флаг `--check-kubernetes`, `--check-postgres` или `--check-rabbitmq`. PostgreSQL probe выполняет SELECT 1 для каждого заданного DSN; AMQP probe открывает и закрывает соединение. |
| LIVE не показывает Node | Посмотрите errors для nodes и RBAC. HTTP 403 оставляет состояние неизвестным. |
| POST возвращает 503, запись pending | Проверьте TLS SAN/CA, vhost, роль издателя, exchange, binding, таблицу и права. Повторите тот же UUID после восстановления. |
| Состояние queued не меняется | Проверьте Consumer, его vhost и DSN той же БД, права чтения очереди и topology/DLQ. |
| CUDA недоступна или cached_main=false | Проверьте Windows driver, тип сборки torch и расположение локальных snapshot-файлов. Обычный doctor проверяет наличие файлов. doctor --inference загружает локальную модель и генерирует ответ. |
| generation=rules при --rag | Поле ml_error содержит код и причину деградации, а прямой CLI возвращает 2. Проверьте версию 1.31, embedding_model и размерность. |
