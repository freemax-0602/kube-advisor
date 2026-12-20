# docker_engine

Устанавливает и удерживает Docker CE и плагины из подписанного репозитория Docker.

| Параметр | Значение |
|---|---|
| Зависимости | Успешный preflight, HTTPS к download.docker.com и Debian mirrors. |
| Переменные | `docker_engine_packages`, `docker_engine_version`, `docker_engine_compose_version` |
| Теги | `docker` |
| Handlers | Роль обходится без handlers. Изменения контейнеров применяет Compose. |

Сервис Docker запущен, server и plugin отвечают ожидаемыми версиями. При конфликте пакетов роль останавливает запуск.

Запускайте роль через `playbooks/infrastructure.yml` с подготовленными зависимостями. [Порядок запуска, переменные и приёмка](../../../../doc/infrastructure-services.md)
