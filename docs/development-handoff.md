# Этап 2 · ревью и интеграция

Исходная точка — feature/diagnostic-mvp, HEAD 0dbd69e, 21 незакоммиченный файл этапа 1. Базовый прогон на Python 3.14.8 дал 40 passed. Итоги первого этапа сохранены в diagnostic-handoff.md. Специализированные AGENTS.md для backend, ML и reviewer в этом дереве отсутствуют.

Порядок работ — повторный аудит и регрессии, асинхронный обмен AuditRequest и сохранение результата, doctor и WSL runbook, проверки на отдельном Python 3.12. Реальные подключения выполняет оператор при отдельной интеграционной приёмке.

Подготовлены Offline doctor, opt-in probes, ASGI factories и Consumer. Ledger хранит AuditRequest, нормализованный снимок и результат в PostgreSQL. Переход pending → queued защищён от перезаписи более позднего состояния. Фиксация попытки предшествует анализу, ack следует за фиксацией результата. SQL передан для ручного применения. Реальный брокер и база в этой сессии не используются.

Первый прогон расширенного набора на CPython 3.12.16 дал 56 passed. Проверены повторная публикация после потерянного confirm, конкурентные доставки, ack после результата, три попытки до DLQ и остановка активного/ожидающего Consumer. Для Linux x86_64 успешно разрешены метаданные всех extras с Python 3.12. Установка ML-стека и выполнение на CUDA ожидают WSL.

## Итог для владельца

**Статус — готово к изолированной интеграционной проверке в WSL.** Рабочее дерево находится в `/Users/freemax0602/Work/Project/kube-advisor-diagnostic-mvp`, ветка `feature/diagnostic-mvp`, базовый SHA `0dbd69e80d01a25b37b4aca3e257cae156dc27a8`. Для ревью оставлены 43 незакоммиченных файла двух этапов, из них 22 добавлены на этапе 2.

В рабочем сценарии API сохраняет выбранный снимок и задание, публикует сообщение, Consumer применяет тот же диагностический код и фиксирует результат до ack. Повтор по ID не заменяет исходный снимок. Статус и результат доступны через HTTP. Для этого добавлен отдельный журнал PostgreSQL и опциональный async-клиент aio-pika. Синхронный адаптер Pika этапа 1 доступен существующим вызывающим сторонам.

### Архитектурное ревью и исправления

| Уровень | Наблюдение | Исправление и проверка |
|---|---|---|
| Critical | Подтверждённых замечаний в проверенной области нет. | Область проверки и границы приведены в security-review.md. |
| High | Разные фильтры DEMO имели одинаковый snapshot_id. В потоке с сохранением это мешает однозначно идентифицировать снимок. | Для namespace задан собственный ID, полный fixture-v1 совместим с прежним контрактом. Регрессия сравнивает три снимка. |
| High | Начальная версия очереди ограничивала видимость задания по mode/context и пропускала настроенный namespace. | Область проверяется для submit и result. Два API с общим журналом и разными namespace покрыты тестом. |
| High | В свободном тексте могли остаться значения accessToken и clientSecret. | Дополнено маскирование. Полностью замаскированный ответ модели не отмечается успешной генерацией. Ошибочные DSN в doctor и проверке изоляции теста не выводятся. |
| Medium | Историческое Normal-событие Scheduled могло вытеснить диагностическое сообщение из retrieval query. | Выбор запроса учитывает специфичный reason и сообщения событий инцидента. Регрессия включает обычное событие перед Warning. |
| Medium | Произвольный mode и timestamp без зоны проходили в публичную модель снимка. | Используются два режима, timezone-aware datetime с нормализацией в UTC и допуск к RAG только в LIVE. |
| Medium | Повторные нажатия A могли запускать новые фоновые операции, поскольку отмена asyncio worker не останавливает работающий поток. | Один активный анализ, одна последняя ожидающая строка, проверка ревизии результата. Повторный refresh во время чтения объединяется. |
| Medium | Дубликат долгой генерации мог упереться в ожидание advisory lock и расходовать бюджет переподключений Consumer. | PostgreSQL try-lock и отдельный путь JobBusy → пауза → nack/requeue. Бюджет вычислений расходуется только при старте анализа. |
| Medium | Размер тела ограничивался в AMQP, но не при чтении HTTP JSON. | ASGI ограничивает входной POST до 4096 байт, тест проверяет 413. |
| Low | Пустой CLI context давал traceback; значение heartbeat, переданное вместе с URL в aio-pika, игнорировалось. | CLI возвращает короткую ошибку, неработающий аргумент удалён. Валидация параметров источника переиспользуется CLI, API и doctor. |

**Ресурсы и отказоустойчивость.** Контекстные менеджеры закрывают соединения с брокером и БД. Очередь использует ручной ack и prefetch=1. Обработка ошибок разделяет сбой зависимости, неисправимое задание, занятую блокировку и ошибку валидации. При отказе retrieval или модели остаётся отчёт по правилам. Небольшое число защитных обработчиков принимает произвольную ошибку опционального SDK, чтобы не раскрыть исходный DSN или диагностические данные. DI на границах Journal, Producer, источника и генератора позволяет проверять эти пути независимо.

### Проверки

| Проверка | Результат |
|---|---|
| Исходный набор, Python 3.14.8 | 40 passed |
| Повторное независимое ревью на CPython 3.12.16 | 62 passed, 1 skipped на промежуточной ревизии. Замечания к областям доступа, блокировкам и heartbeat исправлены. Замечание к выводу ошибочного DSN закрыто отдельной регрессией. |
| Итоговый wheel, новая venv CPython 3.12.16, macOS arm64 | **66 passed, 1 skipped, 0 failed** за 7,48 с. Запуск из каталога вне репозитория с очищенным PYTHONPATH. Импорты broker и doctor проверены из site-packages. Одно DeprecationWarning в Starlette TestClient об имени anyio BlockingPortal. |
| TUI из wheel в PTY | A показывает manifest unknown, Q завершает процесс с кодом 0. Автотесты дополнительно проверяют 120×35, 80×24, поздний результат и повторные нажатия. |
| Doctor и CLI из wheel | Автономный doctor вернул 0 при пустой конфигурации и пустом тестовом cache. connections пуст. JSON CLI вернул rules и гипотезу контрольного Pod. |
| Ruff 0.17.8 | check прошёл, format --check подтвердил форматирование 29 файлов. |
| Dependency check | Установлены wheel и extras test, cluster; проверка согласованности всех 56 установленных пакетов прошла. |
| Linux x86_64, Python 3.12 | uv разрешил метаданные extras test, messaging, cluster, rag с бинарными дистрибутивами. Среди выбранных версий torch 2.16.0, transformers 4.57.6, sentence-transformers 5.7.0, pgvector 0.5.1, psycopg 3.3.10, aio-pika 9.5.8. Это разрешение зависимостей. Драйвер, CUDA и фактическая загрузка моделей предстоят в WSL. |
| Реальные RabbitMQ, PostgreSQL, Kubernetes и GPU | NOT RUN. Обязательный opt-in тест брокера и БД пропущен. |

Собранный wheel и оба тестовых окружения создавались во временном каталоге хоста. Существующее виртуальное окружение владельца не использовалось для установки новых пакетов. Приложение и тесты воспроизводятся из исходников текущего рабочего дерева.

### Файлы этапа 2

| Группа | Добавлены |
|---|---|
| Конфигурация и схема | .env.example, migrations/001_diagnostic_jobs.sql |
| Python-пакет src/kube_advisor | broker.py, config.py, doctor.py, job_api.py, jobs.py, journal.py, model_ids.py |
| Тесты | tests/conftest.py, tests/test_doctor.py, tests/test_jobs.py, tests/test_journal.py, tests/test_stage2_regressions.py, tests/integration/test_rabbitmq_postgres.py |
| Документация | docs/architecture.md, docs/ml-experiments-comparison.md, docs/rabbitmq.md, docs/security-review.md, docs/wsl-deployment.md, docs/integration-testing.md, docs/development-handoff.md |

Изменены существующие файлы первого этапа: pyproject.toml, docs/contracts/audit-request.md, а в src/kube_advisor — __main__.py, api.py, collector.py, diagnostics.py, messaging.py, models.py, rag.py, snapshot.py, tui.py. В tests обновлены test_api.py, test_collector.py, test_diagnostics.py, test_messaging.py, test_rag.py и test_tui.py, включая единое форматирование. Исторический diagnostic-handoff.md, исходные эксперименты и инфраструктура сохранены.

### Следующий шаг

В WSL требуется рабочая копия с незакоммиченными файлами обоих этапов. Из её корня создайте отдельное окружение в свободном каталоге:

```bash
python3.12 -m venv .venv-stage2
source .venv-stage2/bin/activate
python -m pip install -e '.[test,cluster]'
python -m kube_advisor doctor
python -m pytest -q
python -m kube_advisor tui --demo
```

Первый внешний блокер — выделенные PostgreSQL *_test и AMQPS vhost diagnostic-test-* с таблицей, binding, DLX/DLQ и правами тестовых ролей. После их подготовки оператор может запустить `python -m pytest -q tests/integration/test_rabbitmq_postgres.py --run-live-integration`. Следом проверяются доступ к Kubernetes и связка RAG/GPU на RTX 3060. Состояние pending восстанавливается повторным POST с прежним ID; фонового диспетчера для осиротевших pending в пилоте нет. Режим доступа к API, рост журнала и политику хранения нужно согласовать перед длительной эксплуатацией.

[Инструкция WSL](wsl-deployment.md) · [Ручная приёмка](integration-testing.md) · [Схема компонентов](architecture.md) · [Сопоставление ML](ml-experiments-comparison.md) · [RabbitMQ](rabbitmq.md) · [Безопасность](security-review.md)

Рекомендуемое сообщение коммита — `feat(diagnostics): add durable audit jobs and WSL integration checks`.
