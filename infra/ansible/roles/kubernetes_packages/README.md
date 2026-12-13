# kubernetes_packages

Настраивает подписанный источник `pkgs.k8s.io` для v1.31. Устанавливает согласованные cli, kubelet и CRI tools, сверяет версии, удерживает пакеты и проверяет CRI RuntimeReady.

| Параметр запуска | Значение |
|---|---|
| Требования и зависимости | Роли common и containerd, HTTPS к официальному Kubernetes APT и его CDN. |
| Переменные | `kubernetes_packages_names`, `kubernetes_packages_key_sha256`, `kubernetes_deb_version`, `cri_socket`. |
| Handlers | Отсутствуют. |

Из `infra/ansible` с подготовленным Pilot inventory:

```sh
ansible-playbook playbooks/kubernetes.yml --tags kubernetes_packages
```

Установлены согласованные версии и включён kubelet. До bootstrap его конфигурация может отсутствовать. [Общий порядок запуска](../../README.md)
