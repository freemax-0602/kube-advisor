# containerd

Устанавливает пакет `containerd.io` и управляет `/etc/containerd/config.toml`. Использует CRI v1, overlayfs и systemd cgroups. Проверяет сокет и состояние CRI plugin.

| Параметр запуска | Значение |
|---|---|
| Требования и зависимости | Завершённая роль common, доступ к APT Docker Bookworm, отсутствие конфликтующего runtime. |
| Переменные | `containerd_deb_version`, `containerd_key_sha256`, `sandbox_image`, `cri_socket`, `pilot_config_dir`. |
| Handlers | `Restart pilot containerd` |

Из `infra/ansible` с подготовленным Pilot inventory:

```sh
ansible-playbook playbooks/kubernetes.yml --tags containerd
```

Сервис запущен и включён, пакет удерживается на выбранной версии. Handler `Restart pilot containerd` вызывается при изменении шаблона. [Общий порядок запуска](../../README.md)
