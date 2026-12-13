# worker

Подключает чистый worker через декларативный JoinConfiguration. Сверяет регистрацию и локальную идентичность, получает ограниченный token и SPKI hash CA. Временная конфигурация в `/run` удаляется, token отзывается.

| Параметр запуска | Значение |
|---|---|
| Требования и зависимости | Работающие API и Calico, готовый runtime и пакеты на worker, возможность делегировать команды на Control Plane. |
| Переменные | `worker_token_ttl` (15m), `api_endpoint`, `private_ip`, `cri_socket`, `pilot_config_dir`. |
| Handlers | Отсутствуют. |

Из `infra/ansible` с подготовленным Pilot inventory:

```sh
ansible-playbook playbooks/kubernetes.yml --tags worker
```

Узел зарегистрирован и Ready. Существующий проверенный worker пропускает выдачу token и join. [Общий порядок запуска](../../README.md)
