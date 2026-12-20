# Инфраструктура KubeSentinel AI

Terraform в `infra/terraform` описывает три виртуальные машины Debian 12 в Yandex Cloud и их сеть. Ansible в `infra/ansible` устанавливает Kubernetes на двух приватных узлах через SSH bastion. Состояние конкретного стенда оператор проверяет после запуска.

| Документ | На какой вопрос отвечает |
|---|---|
| [Архитектура и схема сети](architecture.md) | Где находятся узлы, как они выходят в интернет и почему сервисы данных вынесены за пределы будущего кластера? |
| [Terraform-модули и cloud-init](modules.md) | Из каких файлов собирается окружение, какие данные получают и возвращают модули и что произойдёт при первой загрузке VM? |
| [Правила сети и доступа](network-access.md) | Какому узлу разрешён каждый порт, что вписать в два CIDR для SSH и WireGuard и как закрыть публичный SSH? |
| [Запуск, проверка и сопровождение](operations.md) | Как запустить тесты, проверить план, применить его, получить данные для Ansible и проверить первый вход? |
| [Первый запуск и приёмка Kubernetes](kubernetes-pilot.md) | Как получить inventory, проверить SSH, установить кластер, проверить повторный запуск и протестировать сеть Pods? |
| [Архитектура Ansible](ansible-architecture.md) | Где выполняются восемь ролей, как они используют Terraform Outputs, узнают существующий кластер и проверяют Calico VXLAN? |
| [PostgreSQL, pgvector и RabbitMQ](infrastructure-services.md) | Как установить сервисы на infra-01, выдать доступ, проверить сохранность данных и восстановить копии? |

## Какие манифесты уже существуют

| Артефакт | Состояние и назначение |
|---|---|
| [Terraform HCL](../infra/terraform/main.tf) | Декларации VPC, подсети, NAT Gateway, Route Table, Security Groups, статического IPv4 и VM. |
| [Шаблон cloud-init](../infra/terraform/modules/compute/templates/cloud-init.yaml.tftpl) | При формировании конфигурации VM Terraform рендерит отдельный YAML с заголовком `#cloud-config` и передаёт его через metadata. Исполнитель на VM — cloud-init. |
| [Terraform Tests](../infra/terraform/environments/pilot/tests/pilot.tftest.hcl) | Семь сценариев с mock Provider для проверки конфигурации без облачного аккаунта. |
| [Ansible и kubeadm](../infra/ansible/README.md) | Восемь ролей, диагностика, Calico VXLAN и отдельный smoke-тест. Сервисы данных имеют отдельный playbook. |

Ключевые решения о размещении компонентов определены в [архитектуре проекта](../Agents.md). Порядок изменений и правила работы с инфраструктурой приведены в [инструкциях DevOps](../agents/devops/Agents.md).
