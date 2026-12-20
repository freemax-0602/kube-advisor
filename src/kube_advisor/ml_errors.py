"""Public ML diagnostics contain only vetted messages."""

from collections.abc import Callable
from contextvars import ContextVar

from .models import MLIssue

progress: ContextVar[Callable[[str], None] | None] = ContextVar("ml_progress", default=None)


def phase(message: str) -> None:
    if callback := progress.get():
        callback(message)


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
