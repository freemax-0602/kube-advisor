# Первый запуск и приёмка Kubernetes Pilot

Руководство начинается с трёх уже созданных VM. Все команды, кроме явно помеченных команд консоли VM, выполняются на рабочей станции владельца в одной сессии shell. Terraform предоставляет адреса. Ansible устанавливает Kubernetes на приватных узлах через `infra-01`.

| Узел | Задача при запуске | Признак готовности |
|---|---|---|
| `infra-01` | Принимает SSH и передаёт соединение к узлам | Успешно проходят обе проверки ProxyJump |
| `k8s-control-01` | kubeadm, API на приватном TCP 6443, stacked etcd | API отвечает на `/readyz`, Node сохраняет taint `control-plane:NoSchedule` |
| `k8s-worker-01` | containerd, kubelet, обычные workloads | Node в состоянии Ready, тестовый сервер планируется на неё |

## 1. Собрать inventory на рабочей станции

Из корня репозитория выполните следующие команды. Для контроллера нужен Python 3.13–3.15. На Mac с несколькими Python при создании venv можно явно вызвать `python3.14`.

```sh
cd infra/ansible
python3 --version
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-controller.txt
ansible --version

umask 077
terraform -chdir=../terraform output -json > terraform-output.json &&
  python scripts/generate_inventory.py terraform-output.json inventory/pilot/hosts.yml &&
  ansible-inventory --graph
```

Убедитесь, что `ansible --version` показывает core 2.22.1 и проектный `infra/ansible/ansible.cfg`. Ожидаемый граф содержит `control_plane` и `workers` внутри `kubernetes`, а `infrastructure` отдельно. Если экспорт вернул ошибку или генератор отверг JSON, остановитесь: на диске может оставаться inventory предыдущего стенда. После пересоздания VM экспорт следует обновить. Если владелец уже сохранил актуальный JSON, начните непосредственно с генератора. [Поля Terraform Outputs](../infra/terraform/outputs.tf)

## 2. Проверить обе ступени SSH

Сначала получите эталонные fingerprints всех трёх машин по доверенному каналу. Например, в доверенной консоли **каждой VM** выполните `ssh-keygen -E sha256 -lf /etc/ssh/ssh_host_ed25519_key.pub`. Имя узла и fingerprint нужны вместе. На рабочей станции команды ниже подставляют SSH user и актуальный адрес из сгенерированного inventory.

```sh
pilot_ssh_target() {
  ansible-inventory --host "$1" |
    python -c 'import json,sys; h=json.load(sys.stdin); print(h["ansible_user"]+"@"+h["ansible_host"])'
}
jump=$(pilot_ssh_target infra-01)
control=$(pilot_ssh_target k8s-control-01)
worker=$(pilot_ssh_target k8s-worker-01)

ssh -4 -p 22 -o HostKeyAlgorithms=ssh-ed25519 -o StrictHostKeyChecking=ask "$jump" hostname
ssh -4 -p 22 -J "${jump}:22" -o HostKeyAlgorithms=ssh-ed25519 -o StrictHostKeyChecking=ask "$control" 'hostname && sudo -n id -u'
ssh -4 -p 22 -J "${jump}:22" -o HostKeyAlgorithms=ssh-ed25519 -o StrictHostKeyChecking=ask "$worker" 'hostname && sudo -n id -u'
```

При первом запросе сверяйте показанный fingerprint соответствующей VM с эталоном. Для bastion ожидается имя `infra-01`, для двух следующих соединений — имя целевого узла и `0` от sudo. Если ключ уже известен OpenSSH, запроса может не быть. При предупреждении о смене ключа заново сверьте fingerprint у владельца VM. Если в локальном SSH config используются персональные настройки для bastion, проверьте применённые параметры командой `ssh -G -p 22 "$jump"`. Далее Ansible использует строгую проверку ключей и пакетный режим.

## 3. Пройти preflight

```sh
ansible-playbook playbooks/preflight.yml
```

У обоих узлов в `PLAY RECAP` должны быть `failed=0` и `unreachable=0`. Проверяются Debian 12, amd64, привилегии, уникальность узлов, маршруты, DNS, время и доступ к репозиториям. Минимумы Pilot составляют 2 и 4 vCPU, 3000 и 6000 MiB доступной системе RAM соответственно, не менее 10 GiB свободного места и ядро от 5.10. Защитная проверка отличает новый узел от частично подготовленного или уже зарегистрированного. Первый запуск требует участия **обоих** Kubernetes-узлов. [Проверки](../infra/ansible/roles/preflight/tasks/main.yml) · [Пороговые значения](../infra/ansible/roles/preflight/defaults/main.yml)

## 4. Развернуть и проверить кластер

```sh
ansible-playbook playbooks/kubernetes.yml
```

Это первый шаг, который меняет конфигурацию узлов. Playbook повторяет preflight, подготавливает Linux, устанавливает containerd 1.7.29 и пакеты Kubernetes v1.31.14. Затем инициализирует Control Plane, применяет Calico v3.29.7, присоединяет worker и запускает итоговую проверку. Пока worker присоединяется, CoreDNS может ожидать размещения. На неизменённом адресном плане API слушает `10.100.10.10:6443`, Pod CIDR равен `10.244.0.0/16`, Service CIDR — `10.96.0.0/16`. [Порядок выполнения](../infra/ansible/playbooks/kubernetes.yml)

Итоговую диагностику можно повторить в любое время. Следующие две команды имеют разное назначение: первая выполняет все проверки Pilot, вторая выводит краткую таблицу Node через Control Plane.

```sh
ansible-playbook playbooks/verify.yml
ansible control_plane -b -m ansible.builtin.command \
  -a 'kubectl --kubeconfig=/etc/kubernetes/admin.conf get nodes -o wide'
```

Критерии приёмки: две Node в состоянии `Ready`, версия `v1.31.14`, runtime `containerd://1.7.29`, ожидаемые private InternalIP, стандартный taint на Control Plane. `verify.yml` также проверяет static Pods, API, CoreDNS, kube-proxy, Calico, IPPool и параметры VXLAN. Поле ROLES у worker может показывать `<none>`: назначение обычного Pod проверяет smoke-тест.

## 5. Проверить повторный запуск и передачу трафика

Зафиксируйте UID узлов и время старта containerd перед повтором. Выполните те же две команды сбора после него.

```sh
ansible control_plane -b -m ansible.builtin.command \
  -a 'kubectl --kubeconfig=/etc/kubernetes/admin.conf get nodes -o custom-columns=NAME:.metadata.name,UID:.metadata.uid'
ansible kubernetes -m ansible.builtin.command -a 'systemctl show containerd -p ActiveEnterTimestamp'

ansible-playbook playbooks/kubernetes.yml
ansible-playbook playbooks/verify.yml
```

На исправном неизменившемся стенде сразу после установки ожидается `changed=0` у основного playbook, UID и время старта сохраняются. Init, join и выдача token должны быть пропущены. Если есть изменения, посмотрите их имена в первом столбце задач и сверяйте причину с ролью.

Когда владелец готов создать временные ресурсы, отдельно запустите:

```sh
ansible-playbook playbooks/smoke.yml -e smoke_approved=true
```

Проверяются Pod-to-Pod между VM, ClusterIP, DNS, внешний HTTPS и действие NetworkPolicy. Для межузловой проверки один клиент временно планируется на Control Plane с toleration. Playbook удаляет созданный им Namespace с проверкой UID. При прерывании процесса проверьте остатки командой `sudo kubectl --kubeconfig=/etc/kubernetes/admin.conf get ns -l app.kubernetes.io/managed-by=kubesentinel-smoke` на Control Plane. [Реализация smoke](../infra/ansible/playbooks/smoke.yml)

## Если запуск остановился

| Где произошёл сбой | Что проверить первым | Как продолжить |
|---|---|---|
| SSH к bastion, timeout/reset | Активный jump-адрес, TCP 22, маршрут с Mac, доверенный исходящий IPv4 и ключ bastion. На macOS проверьте `route -n get "${jump#*@}"`. | Добейтесь успешного `hostname` на bastion, затем проверьте каждый приватный узел. [Диагностика macOS](operations.md) |
| Bastion доступен, но Ansible сообщает UNREACHABLE | Отдельный fingerprint каждого приватного IP, username, доступность ключа в SSH agent, возможность `sudo -n`. | Повторите ручные команды из шага 2, затем preflight. |
| Время или репозиторий в preflight | На указанной VM проверьте `timedatectl show -p NTPSynchronized`, DNS и HTTPS для URL из failed task. HTTP 401 на registry API допускается как проверка достижимости. | После устранения причины повторите preflight. |
| Частичный init/join, конфликт существующего containerd | На проблемном узле прочитайте `sudo journalctl -u kubelet -u containerd -b -n 100 --no-pager`. При доступном API сверьте регистрацию Node и её InternalIP. | Сохраните вывод и согласуйте восстановление. Автоматический сброс мог бы удалить PKI и состояние etcd. |
| Node Ready, smoke не проходит | Определите конкретную проверку: Pod IP, Service, DNS, HTTPS или policy. Сопоставьте состояние calico-node, IPPool, MTU и доступность UDP 4789 между узлами. | Повторите `verify.yml`, затем отдельный smoke после устранения причины. |

### На worker отсутствует vxlan.calico

Node может уже сообщать `Ready`, когда Felix ещё настраивает локальный туннель. Запустите `ansible-playbook playbooks/verify.yml` из `infra/ansible`. Проверка ожидает rollout Calico, сверяет действующий IPPool и повторяет чтение интерфейса с ограничением числа попыток. После появления устройства она проверяет MTU, локальный IPv4 и UDP 4789. Для повторной диагностики достаточно этого playbook.

При повторной ошибке соберите три результата с рабочей станции:

```sh
ansible control_plane -b -m ansible.builtin.command -a 'kubectl --kubeconfig=/etc/kubernetes/admin.conf -n kube-system get pods -l k8s-app=calico-node -o wide'
ansible control_plane -b -m ansible.builtin.command -a 'kubectl --kubeconfig=/etc/kubernetes/admin.conf get ippools.crd.projectcalico.org -o yaml'
ansible workers -b -m ansible.builtin.command -a 'ip -d link show type vxlan'
```

В первой таблице найдите Pod на `k8s-worker-01`. Для `Pending` или ошибки загрузки образа проверьте Events через `kubectl describe pod`. Если контейнер запустился, прочитайте его журнал следующей командой, заменив `POD_NAME` именем из таблицы. При перезапуске контейнера дополнительно используйте `--previous`.

```sh
ansible control_plane -b -m ansible.builtin.command -a 'kubectl --kubeconfig=/etc/kubernetes/admin.conf -n kube-system logs POD_NAME -c calico-node --tail=100'
```

Ожидается один активный IPv4 pool с `cidr: 10.244.0.0/16`, `vxlanMode: Always` и `ipipMode: Never`. Отсутствие устройства на узле и прохождение UDP между VM — разные проверки. Межузловой трафик проверяется smoke-тестом после успешного `verify.yml`.

## Результат локального прогона

На синтетическом inventory прошли 18 unit-тестов, `yamllint`, `ansible-lint --offline`, разбор inventory и syntax-check четырёх playbooks. Списки целей не включали bastion. Семь шаблонов были отрендерены дважды на localhost; второй прогон дал `changed=0`. После проверки SHA-256 исходного артефакта собран Calico overlay через kubectl v1.31.14 и проверены параметры результирующих манифестов.

На контроллере macOS отсутствовал kubeadm v1.31.14. Его собственную проверку конфигурации роли выполняют перед init и join на Debian. В этом прогоне реальные VM и Kubernetes API не использовались. Статус Ready, передача трафика и повторное исполнение ролей на VM подтверждаются шагами 4–5. [Команды локальных тестов и справочник ролей](../infra/ansible/README.md)
