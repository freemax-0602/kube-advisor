# postgresql

Образ расширяет сборку pgvector на PostgreSQL 17 и сохраняет штатный entrypoint. В context входят postgresql.conf и pg_hba.conf. pg_isready проверяет доступность процесса, а отдельный verify выполняет SQL по TLS от имени приложения.

Ansible передаёт BASE_IMAGE с digest из group_vars, копирует явный список файлов и собирает отсутствующий image tag на infra-01. Секреты поступают на этапе запуска. [Версии, доступ, сборка и эксплуатация](../../../doc/infrastructure-services.md)
