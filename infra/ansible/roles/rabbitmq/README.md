# rabbitmq

Готовит брокер и настраивает учётные записи, vhost, точечные разрешения и политики через локальный Management API.

| Параметр | Значение |
|---|---|
| Зависимости | Подготовленный infra_root. Для configure нужны healthy broker, Management и admin credentials. |
| Переменные | `infra_admin`, `infra_vhost`, `infra_broker_users`, `infra_rmq_credentials`, `infra_enable_topology`, `infra_rotate_credentials` |
| Теги | `rabbitmq,rmq_configure` |
| Handlers | Роль обходится без handlers. Изменения контейнеров применяет Compose. |

Ограниченные сервисные учётные записи и политики сохранены в постоянном узле. Очереди и bindings включаются опционально.

Запускайте роль через `playbooks/infrastructure.yml` с подготовленными зависимостями. [Порядок запуска, переменные и приёмка](../../../../doc/infrastructure-services.md)
