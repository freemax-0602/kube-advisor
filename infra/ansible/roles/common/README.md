# common

Готовит две Debian VM. Отключает swap, настраивает private hostname resolution и передаёт ведение `/etc/hosts` от cloud-init к Ansible. Модули и sysctl сохраняются при загрузке и сверяются с живым ядром.

| Параметр запуска | Значение |
|---|---|
| Требования и зависимости | Успешный preflight, cloud-init на Pilot-образе, доступ к Debian APT. |
| Переменные | `common_modules`, `common_sysctls`, `pilot_config_dir`. |
| Handlers | Отсутствуют. |

Из `infra/ansible` с подготовленным Pilot inventory:

```sh
ansible-playbook playbooks/kubernetes.yml --tags common
```

Приватные имена разрешаются через NSS, активный swap выключен, forwarding, bridge netfilter и VXLAN готовы. [Общий порядок запуска](../../README.md)
