# infrastructure_compose

Управляет двумя сервисами в одном Compose project с внешними named volumes.

| Параметр | Значение |
|---|---|
| Зависимости | Готовые build contexts, версии Docker/Buildx/Compose, Vault и TLS от обеих сервисных ролей. |
| Переменные | `infra_project`, `infra_root`, `infra_limits`, `infra_images`, `infra_tls_dirs` |
| Теги | `compose` |
| Handlers | Роль обходится без handlers. Изменения контейнеров применяет Compose. |

Compose config прошёл проверку, образы соответствуют context, контейнеры healthy, ownership volumes совпадает с локальным state.

Запускайте роль через `playbooks/infrastructure.yml` с подготовленными зависимостями. [Порядок запуска, переменные и приёмка](../../../../doc/infrastructure-services.md)
