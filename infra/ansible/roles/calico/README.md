# calico

Собирает официальный VXLAN-манифест с локальными изменениями через kubectl kustomize. Устанавливает CRD перед остальными объектами. Server-side diff ограничивает применение изменениями. Конфликт владения полями останавливает роль.

| Параметр запуска | Значение |
|---|---|
| Требования и зависимости | Работающий Control Plane, kubectl 1.31.14, факты preflight на двух узлах, HTTPS к GitHub и доступ к образам Calico. |
| Переменные | `calico_version`, `calico_manifest_sha256`, `calico_workdir`, `calico_underlay_mtu`, `pod_subnet`. |
| Handlers | Отсутствуют. |

Из `infra/ansible` с подготовленным Pilot inventory:

```sh
ansible-playbook playbooks/kubernetes.yml --tags calico
```

CRD зарегистрированы, применяется IPv4 VXLAN Always с autodetection по InternalIP. Полный rollout проверяется после регистрации worker. [Общий порядок запуска](../../README.md)
