# control_plane

Создаёт четыре kubeadm-документа, валидирует их, проверяет образы и вызывает init для чистого Control Plane. На повторном запуске использует результаты проверки идентичности и готовности кластера.

| Параметр запуска | Значение |
|---|---|
| Требования и зависимости | Завершённые роли common, containerd, kubernetes_packages, приватный адрес, свободный API port перед init. |
| Переменные | `control_ip`, `api_endpoint`, `control_plane_extra_sans`, `kubernetes_version`, `cri_socket`, `pod_subnet`, `service_subnet`, `cluster_domain`, `sandbox_image`. |
| Handlers | Отсутствуют. |

Из `infra/ansible` с подготовленным Pilot inventory:

```sh
ansible-playbook playbooks/kubernetes.yml --tags control_plane
```

Работает private API, admin.conf принадлежит root с режимом 0600. Сохраняется стандартный control-plane taint. На этом этапе CoreDNS может ожидать CNI или worker. [Общий порядок запуска](../../README.md)
