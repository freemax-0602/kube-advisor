"""Local-only, single-owner Qwen inference on cuda:0."""

import fcntl
import os
import stat
from dataclasses import dataclass
from functools import lru_cache
from threading import Lock
from time import perf_counter
from typing import IO, Any

from .ml_errors import MLFailure, cached_model, model_loading, phase
from .model_ids import MODEL
from .models import MLMetrics

_GENERATION_LOCK = Lock()
LIMIT = 512
GPU_LOCK_PATH = f"/tmp/kube-advisor-qwen-{os.getuid()}.lock"


@dataclass
class Loaded:
    tokenizer: Any
    model: Any
    lease: IO
    pid: int


def gpu_lease():
    # Keep the inode stable across exits and all cooperating processes of the WSL user.
    try:
        fd = os.open(
            GPU_LOCK_PATH,
            os.O_RDWR | os.O_CREAT | os.O_CLOEXEC | os.O_NOFOLLOW,
            0o600,
        )
        handle = os.fdopen(fd, "rb+")
        try:
            info = os.fstat(fd)
            if info.st_uid != os.getuid() or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise MLFailure("gpu_lock")
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BaseException:
            handle.close()
            raise
        return handle
    except BlockingIOError:
        raise MLFailure("gpu_busy") from None
    except OSError:
        raise MLFailure("gpu_lock") from None


@lru_cache(maxsize=1)
def _qwen() -> Loaded:
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer

    if not torch.cuda.is_available() or not torch.cuda.is_bf16_supported():
        raise MLFailure("cuda")
    lease = gpu_lease()
    try:
        with model_loading():
            phase("Загрузка токенизатора Qwen…")
            try:
                tokenizer = AutoTokenizer.from_pretrained(MODEL, local_files_only=True)
            except OSError:
                raise MLFailure("weights") from None
            except (TypeError, ValueError, RuntimeError):
                raise MLFailure("tokenization") from None
            phase("Загрузка весов Qwen на GPU…")
            model = AutoModelForCausalLM.from_pretrained(
                MODEL, local_files_only=True, device_map={"": 0}, dtype=torch.bfloat16
            ).eval()
            torch.cuda.synchronize(0)
        return Loaded(tokenizer, model, lease, os.getpid())
    except BaseException:
        lease.close()
        raise


def _run(torch, system, user, metrics):
    runtime = cached_model(_qwen, metrics, "model", "Qwen")
    if runtime.pid != os.getpid():
        raise MLFailure("gpu_busy")
    metrics.inference_device = str(runtime.model.device)
    tokenizer, model = runtime.tokenizer, runtime.model
    phase("Токенизация…")
    try:
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        prompt = tokenizer.apply_chat_template(messages, tokenize=False, add_generation_prompt=True)
        encoded = tokenizer(prompt, return_tensors="pt", add_special_tokens=False)
    except torch.OutOfMemoryError:
        raise
    except ImportError:
        raise
    except Exception:  # noqa: BLE001 — isolate third-party template/tokenizer errors and redact their input.
        raise MLFailure("tokenization") from None
    n = encoded.input_ids.shape[1]
    metrics.input_tokens = n
    if n > 4096:
        raise MLFailure("context")
    baseline = torch.cuda.memory_allocated(0)
    torch.cuda.reset_peak_memory_stats(0)
    inputs = encoded.to(model.device)
    phase("Генерация Qwen…")
    torch.cuda.synchronize(0)
    start = perf_counter()
    output = model.generate(**inputs, max_new_tokens=LIMIT, do_sample=False, use_cache=True)
    torch.cuda.synchronize(0)
    elapsed = perf_counter() - start
    ids = output[0, n:]
    count = ids.numel()
    eos = model.generation_config.eos_token_id
    ended = bool(count and ids[-1].item() in ([eos] if isinstance(eos, int) else eos or []))
    peak = torch.cuda.max_memory_allocated(0)
    metrics.input_tokens, metrics.generated_tokens, metrics.total_tokens = n, count, n + count
    metrics.generation_time_sec = elapsed
    metrics.tokens_per_second = count / elapsed if elapsed else None
    metrics.peak_vram_gib, metrics.extra_vram_mib = peak / 2**30, (peak - baseline) / 2**20
    metrics.ended_with_eos, metrics.truncated = ended, count >= LIMIT and not ended
    try:
        return tokenizer.decode(ids, skip_special_tokens=True)
    except (TypeError, ValueError, OverflowError):
        raise MLFailure("tokenization") from None


def generate(system: str, user: str, metrics: MLMetrics | None = None) -> str:
    try:
        import torch
    except (ImportError, OSError):
        raise MLFailure("dependency") from None
    with _GENERATION_LOCK, torch.inference_mode():
        try:
            return _run(torch, system, user, metrics if metrics is not None else MLMetrics())
        except MLFailure:
            raise
        except torch.OutOfMemoryError:
            code = "oom"
        except ImportError:
            code = "dependency"
        except OSError:
            code = "weights"
        except (RuntimeError, ValueError, TypeError, KeyError, AttributeError, MemoryError):
            code = "generation"
        # Local tensor references and exception tracebacks have been released.
        if code == "oom":
            torch.cuda.empty_cache()
        raise MLFailure(code)
