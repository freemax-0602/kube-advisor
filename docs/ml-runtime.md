# Диагностика ML в WSL2

## Запуск из имеющейся ML-среды

В Bash откройте корень **обновлённой копии этапа 4**. Активируйте уже проверенное ML-окружение с Python 3.12.3 и CUDA PyTorch. Путь к окружению выбирает его владелец. Для запуска приложения прямо из исходников установка пакета не требуется. Убедитесь, что предыдущий процесс Kube-Advisor с Qwen завершён.

```bash
test -f src/kube_advisor/ml_doctor.py
export PYTHONPATH="$PWD/src"
export PYTHONDONTWRITEBYTECODE=1 HF_HUB_OFFLINE=1
python --version
python -m pip check
python -m kube_advisor doctor --json
```

Обычный doctor показывает версии, наличие шардов кеша `main`, доступность CUDA/BF16, VRAM и состояние конфигурации. Он не загружает модели. Если отсутствуют базовые пакеты или Accelerate, используйте отдельное окружение из следующего раздела, затем продолжите здесь.

Передайте существующий **read-only DSN** базы знаний `kube_advisor_dev` на `127.0.0.1:15432`, включая принятые в этом окружении параметры TLS. Если переменная ещё не экспортирована, этот блок запросит её без отображения в терминале и записи значения в историю. Для REPLAY нужен только RAG DSN. Отдельный `KUBE_ADVISOR_JOB_DSN` принадлежит журналу заданий.

```bash
if [[ -z ${KUBE_ADVISOR_RAG_DSN:-} ]]; then
    IFS= read -r -s -p 'Read-only DSN базы знаний: ' KUBE_ADVISOR_RAG_DSN
    printf '\n'
fi
export KUBE_ADVISOR_RAG_DSN

python -m kube_advisor doctor --rag --json
python -m kube_advisor doctor --inference --json
python -m kube_advisor doctor --rag --inference --json
python -m kube_advisor diagnose pod nginx-deployment-75c4d6 -n default --replay --rag --top-k 1
python -m kube_advisor tui --replay --rag
```

Каждая из первых четырёх команд — отдельный процесс. В TUI нажмите **A** дважды последовательно на одном Pod, дожидаясь результата. Первая диагностика загружает Qwen, вторая использует модель из памяти. **Q** завершает процесс. Флаг `--snapshot /путь/к/файлу.json` у CLI и TUI загружает ранее сохранённый нормализованный `Snapshot` версии 1 размером до 8 MiB. Отметка REPLAY и поля `snapshot_id`, `observed_at`, `replay_source` позволяют сопоставить данные с отчётом. Встроенный пример указывает `demo.json`, а сохранённый файл — `file:` и очищенное имя файла. Для автономной проверки по правилам используйте `--demo`.

## Зависимости и защита CUDA-сборки

Профиль `rag` сохраняет прежнюю пару Transformers 4 / Sentence Transformers 5 для ранее подготовленных сред. Профиль `rag-wsl` описывает конкретную проверяемую комбинацию: Transformers 5.27.1, Sentence Transformers 6.3.0, torch 2.15.0+cu132, psycopg 3.3.10, pgvector 0.5.1 и Accelerate от 1.1 до 2 для `device_map`. Верхняя граница для Accelerate исключительная. Эти профили выбирают по одному.

Проверка wheel 5.27.1 подтвердила `dtype`, `device_map`, `local_files_only`, chat template и API генерации. Wheel 6.3.0 требует Transformers 5.x и поддерживает `device="cpu"`, `normalize_embeddings`, `convert_to_numpy` и локальную загрузку. На Mac проверены реальные библиотеки с двумя маленькими моделями со случайными параметрами на CPU. Для приёмки установленных весов и сборки cu132 требуется прогон в WSL. [Transformers 5.27.1](https://pypi.org/project/transformers/5.27.1/) · [Sentence Transformers 6.3.0](https://pypi.org/project/sentence-transformers/6.3.0/)

**Если нужны пакеты приложения**, следующий блок создаёт новый venv. Он использует установленные ML-библиотеки из активной среды через файл `.pth` только в новом окружении. Установка запрашивает базовые зависимости приложения и Accelerate с точным ограничением на torch. Выполняйте блок из корня исходников с активным исходным ML Python. Для первоначальной установки дополнительных пакетов требуется доступ к вашему индексу или wheelhouse.

```bash
ml_python=$(command -v python)
"$ml_python" -c 'import torch; assert torch.__version__ == "2.15.0+cu132"'
ml_site=$("$ml_python" -c 'import sysconfig; print(sysconfig.get_path("purelib"))')
mkdir -p "$HOME/.venvs"
review_env=$(mktemp -d "$HOME/.venvs/kube-advisor-stage4.XXXXXXXX")
"$ml_python" -m venv "$review_env"
review_site=$("$review_env/bin/python" -c 'import sysconfig; print(sysconfig.get_path("purelib"))')
printf '%s\n' "$ml_site" > "$review_site/kube-advisor-existing-ml.pth"
source "$review_env/bin/activate"
printf '%s\n' 'torch==2.15.0+cu132' 'transformers==5.27.1' 'sentence-transformers==6.3.0' > "$review_env/ml-constraints.txt"
python -c 'import torch; assert torch.__version__ == "2.15.0+cu132"'
python -m pip install -c "$review_env/ml-constraints.txt" . 'accelerate>=1.1,<2'
python -m pip check
python -c 'import sys,torch; from pathlib import Path; assert Path(torch.__file__).resolve().is_relative_to(Path(sys.argv[1]).resolve()); print(torch.__version__)' "$ml_site"
```

При конфликте зависимостей остановите установку в новом окружении и проверьте версии в doctor. Установка `.[rag]` в среду с Transformers 5 запрашивает другой стек. Сохраните путь `$review_env`, если планируете повторный запуск в том же venv.

Для проверки отказов Qwen, расшифровки `ml_error.detail_code` и повторной приёмки на RTX 3060 используйте [инструкцию по валидации Stage 5](stage-5-ml-validation-hotfix.md).

## Чтение результатов

| Проверка | Критерий |
|---|---|
| `doctor --rag` | В `ml.catalog` есть версия vector, обе таблицы, число документов и чанков, число совпадений по модели, версии и URL, непустое их пересечение и размерность 384. В `ml.sources` — результат настоящего поиска по `ImagePullBackOff`. По данным владельца ориентир — 5 документов, 172 чанка, Kubernetes Images, chunk 11, similarity 0.882623. Номер и оценка не используются как условие успеха. |
| `doctor --inference` | `ml.ok=true`, `ml.generated_nonempty=true` и метрики тестовой генерации из локального кеша. В инвентаризации доступны `gpu`, `cached_main` и версии библиотек. |
| `doctor --rag --inference` | Один проход REPLAY через штатный pipeline. `ml.report` содержит наблюдения, гипотезу модели, ссылки [DOC-N], реальные источники и метрики. |
| Неуспех | Doctor возвращает код 1, прямой CLI с частичным ML-отчётом — 2. В `ml.error` или `report.ml_error` есть код и безопасное описание. Правила и доступные источники сохраняются для разбора. |

`model_load_time_sec` считает первичную загрузку токенизатора и весов Qwen в процессе; при повторном использовании значение равно 0. `retrieval_time_sec` включает поиск и, на холодном старте, загрузку E5. `generation_time_sec` измеряет `generate` между CUDA-синхронизациями. `pipeline_time_sec` охватывает ML-часть целиком. Время в TUI дополнительно охватывает правила и подготовку отчёта.

`input_tokens`, `generated_tokens`, `total_tokens` относятся к конкретному вызову. Скорость — число новых токенов, делённое на время генерации. `peak_vram_gib` — максимум выделенной PyTorch памяти на устройстве 0, `extra_vram_mib` — превышение исходного уровня этого процесса в интервале измерения. `ended_with_eos` сверяется с EOS ID конфигурации модели. `truncated` означает исчерпание лимита 512 новых токенов без EOS. Неизмеренные значения имеют JSON-значение `null`.

В интегрированном режиме Qwen принадлежит одному `consumer --rag`. TUI, CLI и doctor с inference могут занять ту же GPU при самостоятельном запуске. Блокировка живёт вместе с кешированной моделью и освобождается ядром при выходе процесса. Код `gpu_busy` подсказывает завершить владельца модели. Для последовательной приёмки CLI/TUI завершите Consumer штатно. [Ограничения и коды ошибок](known-issues.md)
