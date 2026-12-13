# rabbitmq

Образ расширяет официальный RabbitMQ Management. enabled_plugins включает Management, конфигурация открывает AMQPS и задаёт пороги памяти и диска. Healthcheck использует rabbitmq-diagnostics. Данные и cookie сохраняются на volume с постоянным nodename.

Ansible передаёт BASE_IMAGE с digest из group_vars, копирует явный список файлов и собирает отсутствующий image tag на infra-01. Секреты поступают на этапе запуска. [Версии, доступ, сборка и эксплуатация](../../../doc/infrastructure-services.md)
