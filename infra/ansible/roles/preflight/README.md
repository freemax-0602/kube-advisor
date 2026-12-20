# preflight

Проверяет принадлежность, адресацию и пригодность обоих узлов до первого изменения. Сопоставляет локальные kubeadm-файлы, machine-id и регистрацию через приватный API. Результат `preflight_node` живёт в памяти текущего запуска.

| Параметр запуска | Значение |
|---|---|
| Требования и зависимости | SSH ProxyJump, проверенные host keys, Python 3, sudo, Debian 12/systemd, iproute2, синхронизация времени, DNS и HTTPS. Должны участвовать оба узла. |
| Переменные | `preflight_min_disk_gib`, `preflight_min_memory_mib` по ролям, `preflight_min_kernel`, `preflight_urls`, сети из group_vars. |
| Handlers | Отсутствуют. |

Из `infra/ansible` с подготовленным Pilot inventory:

```sh
ansible-playbook playbooks/preflight.yml
```

Проверки пройдены на двух уникальных VM либо выдана ошибка с причиной остановки. [Общий порядок запуска](../../README.md)
