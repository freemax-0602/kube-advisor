# postgresql

Готовит PostgreSQL build context, TLS, файл bootstrap и backup.sh. После старта сверяет БД, роли, ACL и pgvector.

| Параметр | Значение |
|---|---|
| Зависимости | Подготовленный infra_root. Для configure нужны healthy PG, psycopg2 и доступ к Vault. |
| Переменные | `infra_database`, `infra_owner`, `infra_app`, `infra_migrator`, `infra_pg_credentials`, `infra_rotate_credentials` |
| Теги | `postgresql,pg_configure` |
| Handlers | Роль обходится без handlers. Изменения контейнеров применяет Compose. |

БД в UTF-8, роли разделены, расширение vector доступно в целевой базе. При дрейфе опасных прав требуется проверка владельца.

Запускайте роль через `playbooks/infrastructure.yml` с подготовленными зависимостями. [Порядок запуска, переменные и приёмка](../../../../doc/infrastructure-services.md)
