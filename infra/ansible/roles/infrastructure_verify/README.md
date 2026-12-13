# infrastructure_verify

Проверяет Docker runtime settings, health, фактические SQL-права приложения, pgvector, конфигурацию RabbitMQ и alarms.

| Параметр | Значение |
|---|---|
| Зависимости | Готовые сервисы после configure, psycopg2, установленный broker.py и Vault. |
| Переменные | `infra_project`, `infra_versions`, `infra_limits`, `infra_tls_dirs`, `infra_pg_credentials`, `infra_rmq_credentials` |
| Теги | `verify` |
| Handlers | Роль обходится без handlers. Изменения контейнеров применяет Compose. |

Проверки завершаются с changed=0. Изолированные smoke с изменением тестовых данных запускаются отдельным playbook.

Запускайте роль через `playbooks/infrastructure.yml` с подготовленными зависимостями. [Порядок запуска, переменные и приёмка](../../../../doc/infrastructure-services.md)
