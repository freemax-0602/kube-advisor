"""Public ML diagnostics contain only vetted messages."""

from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from time import perf_counter

from .models import MLIssue, MLMetrics

progress: ContextVar[Callable[[str], None] | None] = ContextVar("ml_progress", default=None)


def phase(message: str) -> None:
    if callback := progress.get():
        callback(message)


_load_measurement: ContextVar[tuple[MLMetrics, str] | None] = ContextVar("load_measurement", default=None)


def cached_model(loader, metrics, kind, label):
    """Call under the model's ownership lock so the hit belongs to this request."""
    if metrics is None:
        return loader()
    hit = bool(loader.cache_info().currsize)
    setattr(metrics, kind + "_cache_hit", hit)
    timing = kind + "_load_time_sec"
    if hit:
        setattr(metrics, timing, 0.0)
        phase("Модель уже в памяти · " + label)
    token = _load_measurement.set((metrics, timing))
    try:
        return loader()
    finally:
        _load_measurement.reset(token)


@contextmanager
def model_loading():
    """Time actual loader calls, including a partially failed load."""
    start = perf_counter()
    try:
        yield
    finally:
        if measurement := _load_measurement.get():
            metrics, field = measurement
            setattr(metrics, field, perf_counter() - start)


MESSAGES = {
    "dependency": "Отсутствует или несовместима библиотека ML. Проверьте doctor и pip check.",
    "rag_dsn": "Требуется отдельный KUBE_ADVISOR_RAG_DSN базы знаний.",
    "database": "База знаний недоступна. Проверьте адрес, порт, TLS и доступность PostgreSQL.",
    "authentication": "PostgreSQL отклонил учётные данные. Проверьте роль базы знаний.",
    "permission": "Роли PostgreSQL недоступно чтение базы знаний.",
    "schema": "Не найдены необходимые таблицы или столбцы схемы rag.",
    "vector": "Расширение vector недоступно в выбранной базе знаний.",
    "dimension": "Размерность embedding несовместима с E5 (384).",
    "filters": "Нет совместимых чанков для модели, версии документации и разрешённых URL.",
    "empty": "Семантический поиск вернул пустую выдачу.",
    "embedding": "Не удалось вычислить embedding контрольного запроса.",
    "weights": "Локальный кеш модели неполон или файлы недоступны.",
    "cuda": "Для Qwen требуется доступная CUDA с поддержкой BF16.",
    "gpu_busy": "GPU уже зарезервирована другим процессом Kube-Advisor. Завершите владельца модели.",
    "gpu_lock": "Не удалось подтвердить монопольное владение GPU.",
    "oom": "Недостаточно памяти CUDA. Освободите VRAM перед повторной попыткой.",
    "context": "Вход превышает лимит локального анализа (4096 токенов). Выберите контейнер или уменьшите top-k.",
    "tokenization": "Не удалось загрузить токенизатор или применить chat template.",
    "generation": "Ошибка загрузки Qwen или генерации ответа.",
    "validation": "Ответ модели отклонён при проверке текста и ссылок на источники.",
}


class MLFailure(RuntimeError):
    def __init__(self, code: str):
        self.issue = MLIssue(code=code, message=MESSAGES[code])
        super().__init__(self.issue.message)
