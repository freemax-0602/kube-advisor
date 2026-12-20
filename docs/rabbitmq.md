# Диагностическое задание через RabbitMQ

API заданий сохраняет запрос и снимок в app.diagnostic_jobs. Сообщение содержит версию, request_id, snapshot_id и target. Поля AMQP message_id и correlation_id равны request_id. Старый v1 без correlation_id принимается, если message_id совпадает с телом. Клиент читает результат из PostgreSQL через GET. Для этого потока используется существующий direct exchange audit.requests.exchange, routing key и очередь audit.requests. Тело ограничено 4096 байт. [Исходный контракт v1](contracts/audit-request.md)

```mermaid
sequenceDiagram
  participant Client
  participant API
  participant PG as PostgreSQL
  participant MQ as RabbitMQ
  participant Worker
  Client->>API: POST /api/v1/jobs с UUID и target
  API->>PG: INSERT pending, immutable request + snapshot
  API->>MQ: mandatory, persistent, message_id + correlation_id
  MQ-->>API: publisher confirm
  API->>PG: pending → queued, если состояние ещё pending
  API-->>Client: 202, request_id и состояние
  MQ->>Worker: delivery, prefetch 1
  Worker->>PG: взять session lock, проверить запись, увеличить attempts
  Worker->>Worker: проанализировать сохранённый snapshot
  Worker->>PG: сохранить report и completed
  Worker-->>MQ: ack
  Client->>API: GET /api/v1/jobs/{request_id}
  API-->>Client: состояние, число попыток, report
```

| Ситуация | Действие |
|---|---|
| Нет confirm, unroutable или потеря соединения | Издатель делает до трёх попыток с паузами 0,5 и 1 с. Клиент получает 503 при исчерпании бюджета и повторяет POST с тем же UUID. Состояние pending переживает рестарт API. Автоматического фонового сканирования pending нет. |
| Повтор POST | Возвращается прежний запрос. При pending API повторяет публикацию того же сообщения. Конфликт target или источника даёт 409. LIVE API ограничивает namespace, попытка постановки вне него даёт 422. |
| Повтор доставки | Завершённая запись подтверждается без нового анализа. При занятой сессии Consumer выдерживает паузу и отправляет nack с requeue. Попытка анализа при этом не расходуется. |
| Ошибка обработки | Перед запуском фиксируется номер попытки. После временной ошибки — nack с requeue; после третьей — failed и nack без requeue. Отсутствующий целевой ресурс завершает задание сразу. |
| Некорректное сообщение, конфликт ID/снимка, неизвестный запрос | nack без requeue направляет его в настроенный DLX и audit.requests.dlq. При отсутствии DLX брокер может удалить сообщение. |
| Ошибка сохранения или потеря соединения | Consumer оставляет доставку неподтверждённой. Закрытие канала позволяет повторную доставку. За запуск допустимы три сеанса соединения с паузами 1 и 2 с. После исчерпания Consumer возвращает ненулевой код. |
| SIGTERM/SIGINT | Consumer завершает активный анализ, сохраняет результат, подтверждает доставку и закрывает канал. При аварийном завершении повтор получает сохранённое состояние и бюджет попыток. |

**Перед интеграцией.** Оператор подготавливает существующую топологию с durable queue, DLX и DLQ, схему app и таблицу по SQL из migrations. Producer нужна запись в exchange, Consumer — чтение очереди. Приложение использует ensure=False и не объявляет topology. Для БД нужны CONNECT, USAGE на app и права на diagnostic_jobs: API — SELECT, INSERT, UPDATE(state); Consumer — SELECT, UPDATE(state, attempts, report). RAG использует отдельный read-only DSN. Длительная ML-генерация требует прямой сессии PostgreSQL или session pooling для advisory lock. Transaction pooling для Consumer несовместим.

Гарантия доставки — at-least-once. Результат по ID сохраняется один раз при штатной работе с блокировкой; авария после вычисления и до сохранения может вызвать повторное вычисление. Режим rules после ошибки RAG считается завершённой диагностикой с объяснением в missing. [Publisher confirms и ack](https://www.rabbitmq.com/docs/confirms) · [Dead lettering](https://www.rabbitmq.com/docs/dlx) · [aio-pika API](https://docs.aio-pika.com/apidoc.html)
