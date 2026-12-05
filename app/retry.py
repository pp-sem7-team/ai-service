"""Повторы с дедлайном (чистая логика, без зависимости от openai/pydantic).

Классификация исключений передаётся снаружи (см. app/services/llm.py), поэтому
модуль тестируется отдельно, с подменой часов.
"""
import time
from dataclasses import dataclass
from typing import Callable, Optional, TypeVar

from app.errors import INTERNAL_ERROR, GenerationError

T = TypeVar("T")


@dataclass
class Classified:
    error: GenerationError
    retryable: bool
    wait: Optional[float] = None  # пауза, которую просит провайдер (retry-after), сек


def run_with_retries(
    call: Callable[[float], T],
    classify: Callable[[Exception], Optional[Classified]],
    *,
    max_retries: int,
    deadline_seconds: float,
    backoff_seconds: float,
    attempt_timeout: float,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
    logger=None,
) -> T:
    """Вызывает call(timeout) до max_retries+1 раз, не выходя за общий дедлайн.

    - GenerationError из call пробрасывается как есть (повтор бессмыслен);
    - classify(exc) is None -> неожиданная ошибка, пробрасывается без изменений;
    - не-повторяемая ошибка -> сразу GenerationError;
    - иначе пауза (retry-after или экспоненциальная) и новая попытка, если пауза
      укладывается в остаток дедлайна.
    """
    start = monotonic()
    attempts = max_retries + 1
    last: Optional[GenerationError] = None

    for attempt in range(1, attempts + 1):
        remaining = deadline_seconds - (monotonic() - start)
        if remaining <= 0:
            break
        try:
            return call(min(attempt_timeout, remaining))
        except GenerationError:
            raise
        except Exception as exc:
            classified = classify(exc)
            if classified is None:
                raise
            last = classified.error
            tagged = GenerationError(last.code, f"{last.message} (attempt {attempt}/{attempts})")
            if not classified.retryable or attempt == attempts:
                raise tagged from exc

            wait = classified.wait if classified.wait is not None else backoff_seconds * 2 ** (attempt - 1)
            remaining = deadline_seconds - (monotonic() - start)
            if wait >= remaining:
                raise GenerationError(
                    last.code,
                    f"{last.message} (attempt {attempt}/{attempts}; "
                    f"needed to wait {wait:.0f}s, only {max(remaining, 0):.0f}s left before deadline)",
                ) from exc
            if logger:
                logger.warning("%s; retrying in %.1fs (attempt %d/%d)", last.message, wait, attempt, attempts)
            sleep(wait)

    if last is not None:
        raise GenerationError(last.code, f"{last.message} (generation deadline of {deadline_seconds:.0f}s exceeded)")
    raise GenerationError(INTERNAL_ERROR, f"generation deadline of {deadline_seconds:.0f}s exceeded")
