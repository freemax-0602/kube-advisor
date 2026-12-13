# infrastructure_common

Проверяет выделенный bastion, подготавливает системные библиотеки, закрытые рабочие каталоги и версионированные TLS-файлы.

| Параметр | Значение |
|---|---|
| Зависимости | Debian 12 amd64, Python 3, sudo, inventory с private_ip и Vault. |
| Переменные | `infra_root`, `infra_project`, `infra_tls`, `infra_pg_credentials`, `infra_rmq_credentials` |
| Теги | `preflight,common` |
| Handlers | Роль обходится без handlers. Изменения контейнеров применяет Compose. |

Все проверки допускают развёртывание. Каталоги принадлежат root, ключи доступны сервисам только через индивидуальные mount.

Запускайте роль через `playbooks/infrastructure.yml` с подготовленными зависимостями. [Порядок запуска, переменные и приёмка](../../../../doc/infrastructure-services.md)
