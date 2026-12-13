# cluster_verify

Проверяет оба Node, версии kubelet и runtime, InternalIP, taint и готовность статических Pods, etcd, API, CoreDNS, kube-proxy и Calico. Сопоставляет единый IPPool, MTU, VXLAN port и локальный адрес с конфигурацией.

| Параметр запуска | Значение |
|---|---|
| Требования и зависимости | Оба узла зарегистрированы. Используется `/etc/kubernetes/admin.conf` на Control Plane и делегированное чтение интерфейсов worker. |
| Переменные | `cluster_verify_retries`, `cluster_verify_delay`, `admin_kubectl`, адресный план и версии из inventory. |
| Handlers | Отсутствуют. |

Из `infra/ansible` с подготовленным Pilot inventory:

```sh
ansible-playbook playbooks/verify.yml
```

Проверена ожидаемая топология. В выводе доступны nodes, pods, events и подробный readyz. Проверку передачи трафика выполняет отдельный smoke-playbook. [Общий порядок запуска](../../README.md)
