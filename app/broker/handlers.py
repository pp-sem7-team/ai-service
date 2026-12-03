"""Обработка команд RabbitMQ без зависимости от pika (чистая логика, тестируется отдельно).

Handler получает routing key команды, её message_id и тело, а возвращает Outcome:

- PUBLISH — опубликовать результат (done или failed), затем ack команды;
- REJECT  — команда невалидна и ответить на неё нельзя (битый JSON, нет message_id или ID ресурса):
            nack с requeue=false, сообщение уходит в DLQ;
- RETRY   — неожиданный сбой: nack с requeue=true (после x-delivery-limit — в DLQ).
"""
import json
import logging
import threading
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Dict, List, Optional

from pydantic import TypeAdapter, ValidationError

from app.errors import INTERNAL_ERROR, GenerationError
from app.schemas import BranchChange, StructuredChange

logger = logging.getLogger("ai_service.broker.handlers")

_CHANGES_ADAPTER = TypeAdapter(List[StructuredChange])
_BRANCH_ADAPTER = TypeAdapter(List[BranchChange])


class Action(str, Enum):
    PUBLISH = "publish"
    REJECT = "reject"
    RETRY = "retry"


@dataclass(frozen=True)
class Outcome:
    action: Action
    result_key: Optional[str] = None  # routing key результата (для PUBLISH)
    payload: Optional[dict] = None  # тело результата (для PUBLISH)
    reason: str = ""  # причина для лога (REJECT / RETRY)


class InvalidCommand(Exception):
    """Команда не прошла проверку полезной нагрузки: отвечаем failed/internal_error."""


@dataclass
class Generators:
    """Функции AI-сервиса; подменяются в тестах."""

    analyze: Callable[[str], list]
    commit: Callable[[list], Any]
    pull_request: Callable[[str, list], Any]


@dataclass(frozen=True)
class CommandSpec:
    result_key: str
    id_field: str
    parse: Callable[[dict], tuple]  # payload -> аргументы генерации
    run: Callable[[Generators, tuple], dict]  # -> поля результата для status=done


def _describe(exc: ValidationError) -> str:
    """Краткое описание ошибки валидации без входных данных (в них может быть код/diff)."""
    parts = []
    for err in exc.errors()[:3]:
        loc = ".".join(str(p) for p in err.get("loc", ())) or "payload"
        parts.append(f"{loc}: {err.get('msg', 'invalid')}")
    return "; ".join(parts)[:500]


def _required_str(data: dict, field: str) -> str:
    value = data.get(field)
    if not isinstance(value, str) or not value.strip():
        raise InvalidCommand(f"{field} must be a non-empty string")
    return value


def _parse_changes(value: Any, field: str, adapter: TypeAdapter) -> list:
    if not isinstance(value, list) or not value:
        raise InvalidCommand(f"{field} must be a non-empty array")
    try:
        return adapter.validate_python(value)
    except ValidationError as exc:
        raise InvalidCommand(f"invalid {field}: {_describe(exc)}") from exc


def _parse_analysis(data: dict) -> tuple:
    return (_required_str(data, "raw_diff"),)


def _parse_commit(data: dict) -> tuple:
    return (_parse_changes(data.get("structured_changes"), "structured_changes", _CHANGES_ADAPTER),)


def _parse_pr(data: dict) -> tuple:
    branch = _required_str(data, "branch_name")
    return branch, _parse_changes(data.get("changes"), "changes", _BRANCH_ADAPTER)


def _run_analysis(gen: Generators, args: tuple) -> dict:
    changes = gen.analyze(*args)
    # В результате — голый массив пунктов, без обёртки (AI_SERVICE_FORMATS.md, раздел 3).
    return {"structured_changes": [c.model_dump(mode="json") for c in changes]}


def _run_commit(gen: Generators, args: tuple) -> dict:
    result = gen.commit(*args)
    return {"type": result.type.value, "scope": result.scope, "message": result.message}


def _run_pr(gen: Generators, args: tuple) -> dict:
    result = gen.pull_request(*args)
    return {"title": result.title, "description": result.description}


SPECS: Dict[str, CommandSpec] = {
    "analysis.request": CommandSpec("analysis.result", "analysis_id", _parse_analysis, _run_analysis),
    "commit.request": CommandSpec("commit.result", "commit_id", _parse_commit, _run_commit),
    "pull_request.request": CommandSpec("pull_request.result", "pull_request_id", _parse_pr, _run_pr),
}


class ResultCache:
    """TTL + LRU кэш готовых результатов по message_id команды.

    Нужен для идемпотентности при повторной доставке (например, результат опубликован,
    а ack потерян): LLM второй раз не вызывается, результат публикуется снова с тем же
    correlation_id, а backend отбросит дубликат (раздел «Идемпотентность»).
    Кэш живёт в памяти процесса: после рестарта команда будет обработана заново, это безопасно.
    """

    def __init__(self, ttl_seconds: float, max_entries: int, monotonic: Callable[[], float] = time.monotonic):
        self._ttl = ttl_seconds
        self._max = max_entries
        self._monotonic = monotonic
        self._items: "OrderedDict[str, tuple]" = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: str) -> Optional[tuple]:
        with self._lock:
            item = self._items.get(key)
            if item is None:
                return None
            expires, value = item
            if expires <= self._monotonic():
                del self._items[key]
                return None
            self._items.move_to_end(key)
            return value

    def put(self, key: str, value: tuple) -> None:
        with self._lock:
            self._items[key] = (self._monotonic() + self._ttl, value)
            self._items.move_to_end(key)
            while len(self._items) > self._max:
                self._items.popitem(last=False)


def _failed(spec: CommandSpec, resource_id: str, error: GenerationError) -> Outcome:
    return Outcome(
        Action.PUBLISH,
        spec.result_key,
        {spec.id_field: resource_id, "status": "failed", "error": error.to_dict()},
    )


class CommandHandler:
    def __init__(self, generators: Generators, cache: Optional[ResultCache] = None):
        self._gen = generators
        self._cache = cache

    def handle(self, routing_key: str, message_id: Optional[str], body: bytes) -> Outcome:
        spec = SPECS.get(routing_key)
        if spec is None:
            return Outcome(Action.REJECT, reason=f"unknown routing key {routing_key!r}")
        if not message_id:
            return Outcome(Action.REJECT, reason="command has no message_id, cannot correlate a result")

        if self._cache is not None:
            cached = self._cache.get(message_id)
            if cached is not None:
                logger.info("duplicate command %s (%s): republishing cached result", message_id, routing_key)
                return Outcome(Action.PUBLISH, *cached)

        try:
            data = json.loads(body)
        except (ValueError, UnicodeDecodeError) as exc:
            return Outcome(Action.REJECT, reason=f"payload is not valid JSON: {exc}")
        if not isinstance(data, dict):
            return Outcome(Action.REJECT, reason="payload must be a JSON object")

        resource_id = data.get(spec.id_field)
        try:
            uuid.UUID(str(resource_id))
        except ValueError:
            return Outcome(Action.REJECT, reason=f"{spec.id_field} is missing or not a UUID")
        resource_id = str(resource_id)

        try:
            try:
                args = spec.parse(data)
            except InvalidCommand as exc:
                raise GenerationError(INTERNAL_ERROR, f"invalid {routing_key} payload: {exc}") from exc
            outcome = Outcome(
                Action.PUBLISH,
                spec.result_key,
                {spec.id_field: resource_id, "status": "done", **spec.run(self._gen, args)},
            )
        except GenerationError as exc:
            logger.warning("%s %s failed: %s", routing_key, resource_id, exc)
            outcome = _failed(spec, resource_id, exc)
        except Exception as exc:  # неожиданный сбой: nack requeue=true
            logger.exception("%s %s: unexpected error", routing_key, resource_id)
            return Outcome(Action.RETRY, reason=f"{type(exc).__name__}: {exc}")

        if self._cache is not None:
            self._cache.put(message_id, (outcome.result_key, outcome.payload))
        return outcome
