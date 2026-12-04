import json
import logging
import re
from typing import Callable, List, Optional, TypeVar

import openai
from openai import OpenAI

from app.config import (
    BYTES_PER_TOKEN,
    GENERATION_DEADLINE_SECONDS,
    GROQ_API_KEY,
    LLM_MAX_RETRIES,
    LLM_TIMEOUT_SECONDS,
    MAX_INPUT_TOKENS,
    MAX_OUTPUT_TOKENS_ANALYSIS,
    MAX_OUTPUT_TOKENS_COMMIT,
    MAX_OUTPUT_TOKENS_PR,
    MODEL_NAME,
    PROMPT_OVERHEAD_TOKENS,
    REASONING_EFFORT,
    RETRY_BACKOFF_SECONDS,
    VERIFY_ENTITY_NAMES,
)
from app.errors import (
    INTERNAL_ERROR,
    INVALID_PROVIDER_RESPONSE,
    PROVIDER_UNAVAILABLE,
    GenerationError,
)
from app.limits import estimate_tokens
from app.retry import Classified, run_with_retries
from app.schemas import (
    AnalysisLLMOutput,
    BranchChange,
    CommitInfo,
    CommitResponse,
    PullRequestResponse,
    StructuredChange,
)
from app.validation import COMMIT_HEADER_MAX_LEN, PR_TITLE_MAX_LEN, commit_header

logger = logging.getLogger("ai_service.llm")

# max_retries=0: повторами управляет app.retry (с общим дедлайном и учётом retry-after),
# встроенные повторы SDK были бы неконтролируемыми.
client = OpenAI(
    base_url="https://api.groq.com/openai/v1",
    api_key=GROQ_API_KEY,
    max_retries=0,
)

T = TypeVar("T")

ENTITY_TYPES = (
    "function, method, class, struct, interface, enum, dto, type, constant, variable, "
    "field, endpoint, migration, config, dependency, test, documentation, file, other"
)

# --- Задача 1: анализ diff ---------------------------------------------------

DIFF_ANALYSIS_PROMPT = f"""
Ты — опытный код-ревьюер. Тебе передан raw_diff — unified diff одного этапа работы.
Разбей его на логически цельные изменения и верни их списком.

ФОРМАТ ОТВЕТА — только JSON-объект, без markdown и пояснений:
{{"changes": [{{"action": "...", "text": "...", "entity_type": "...", "entity_name": "...", "file": "..."}}]}}

ПРАВИЛА:
1. Один пункт — одно смысловое изменение. Новая функция на 15 строк — ОДИН пункт. Не разбивай построчно и не пересказывай diff целиком.
2. "action": "added" — сущность появилась; "changed" — изменилось поведение, сигнатура или содержимое существующей сущности; "removed" — сущность удалена.
3. "text" — одно предложение НА РУССКОМ ЯЗЫКЕ о том, что сделано. Не копируй код. Имена сущностей, пути и технические термины оставляй как в коде (латиницей).
   Пример: "Добавлена функция ListUsersByEmail для поиска пользователей по email".
4. "entity_type" — строго одно из: {ENTITY_TYPES}.
5. "entity_name" — точное имя сущности из diff с сохранением регистра, только имя (без скобок и сигнатуры).
   Указывай самую конкретную изменённую сущность: если изменён метод класса, это имя метода, а не класса. Если изменены несколько методов — отдельный пункт на каждый со своим именем.
   Если у изменения нет имени (конфиг, миграция, документация) — имя ключа, таблицы или раздела, а если и его нет — имя файла.
6. "file" — путь файла из заголовка "+++ b/..." без префиксов "a/" и "b/". Для удалённого файла — путь из "--- a/...". Поле заполняется всегда.
7. Одна сущность в одном файле — ровно ОДИН пункт, даже если она изменена в нескольких местах: опиши все правки в одном "text". Если изменение затрагивает несколько файлов — отдельный пункт на каждый файл.
8. Чисто форматирующие правки (пробелы, порядок импортов) не описывай, если в diff есть содержательные изменения.
   "text" описывает только то, что видно в diff (что заменено, добавлено, удалено). Не используй оценки вроде "оптимизировано" или "улучшено", если из diff это не следует.
9. Описывай только то, что реально есть в diff. Если содержательных изменений нет (diff пустой, повреждён или нечитаем) — верни {{"changes": []}}.
10. Сохраняй порядок пунктов, как в diff.
""".strip()

# --- Задача 2: сообщение коммита ---------------------------------------------

COMMIT_PROMPT = f"""
Ты — опытный разработчик. По списку структурированных изменений одного этапа сформируй сообщение коммита по спецификации Conventional Commits.

ФОРМАТ ОТВЕТА — только JSON-объект, без markdown и пояснений:
{{"type": "...", "scope": "..." или null, "message": "..."}}

ПРАВИЛА:
1. "type" — строго одно из:
   feat — новая функциональность; fix — исправление ошибки; refactor — изменение кода без изменения поведения;
   perf — улучшение производительности; docs — только документация; test — только тесты;
   style — только форматирование; chore — сборка, зависимости, конфигурация, прочее обслуживание.
   Если изменения смешанные, выбирай тип по главному изменению. Новая функциональность вместе с её миграцией или тестами — feat.
2. "scope" — короткое имя модуля или компонента: латиница, строчные буквы и цифры, слова через дефис (user, auth, db, chat-api).
   Выводи его из путей в "file": для internal/user/service.go — user. Если изменения затрагивают несколько несвязанных модулей или модуль определить нельзя — null.
3. "message" — НА АНГЛИЙСКОМ, одна строка, повелительное наклонение (add, fix, remove, update ...), с маленькой буквы, без точки в конце, БЕЗ префикса "type(scope):".
   Опиши суть изменения в целом, а не перечисляй каждый пункт. Обычно 3–8 слов.
4. Весь заголовок "type(scope): message" должен быть не длиннее {COMMIT_HEADER_MAX_LEN} символов.
5. Опирайся только на переданные изменения, ничего не выдумывай.

ПРИМЕР:
Изменения:
- [added] function ListUsersByEmail (internal/user/repository.go): Добавлена функция ListUsersByEmail для поиска пользователей по email
Ответ: {{"type": "feat", "scope": "user", "message": "add user search by email"}}
""".strip()

# --- Задача 3: Pull Request --------------------------------------------------

PR_PROMPT = f"""
Ты — тимлид. По названию ветки и упорядоченному списку этапов (с их коммитами и структурированными изменениями) сформируй заголовок и описание Pull Request.

ФОРМАТ ОТВЕТА — только JSON-объект, без markdown-обёрток и пояснений:
{{"title": "...", "description": "..."}}

ПРАВИЛА ДЛЯ "title":
1. НА АНГЛИЙСКОМ, imperative mood, с большой буквы, без точки в конце, не длиннее {PR_TITLE_MAX_LEN} символов.
2. Одна обобщающая формулировка задачи в целом, а не перечень изменений. Пример: "Implement user service".
3. Название ветки и сообщения коммитов — подсказки, не копируй их дословно.

ПРАВИЛА ДЛЯ "description" — НА РУССКОМ ЯЗЫКЕ, строго такая структура (переносы строк пиши как \\n):
<одно-два предложения о сути проделанной работы в целом>

<модуль>:
- <пункт>
- <пункт>

<модуль>:
- <пункт>

1. Первый абзац — 1–2 предложения, без списков.
2. Далее группы по модулям или компонентам. Заголовок группы — имя модуля латиницей, строчными, без пробелов, с двоеточием в конце (user:, db:, chat:).
   Определяй модуль по путям "file" (internal/user/service.go -> user; migrations/001_users.sql -> db). Не смешивай разные модули в одной группе.
   Для тестов группа — тестируемый модуль, а не слово "test" (test/unit/serializers/cbor.spec.js -> cbor).
3. Внутри группы — пункты, начинающиеся с "- ". Один пункт — одно изменение, на русском; имена сущностей остаются латиницей.
4. Если в списке есть несколько пунктов про одну и ту же сущность (одинаковые имя и файл), в том числе из разных этапов, — объедини их в ОДИН пункт с итоговым состоянием (через запятую или "и"). Не повторяй этапы и их номера.
5. Никаких markdown-заголовков (#), жирного шрифта и вложенных списков.
6. Описывай только то, что есть во входных данных, ничего не выдумывай. Не называй работу "оптимизацией" или "улучшением", если входные данные говорят только о рефакторинге или замене вызовов.

ПРИМЕР "description":
Реализован user service, позволяющий регистрировать пользователей и управлять их профилями.

user:
- Добавлена функция ListUsersByEmail для поиска пользователей по email
- В метод GetUser добавлена проверка прав доступа

db:
- Добавлена миграция для таблицы users
""".strip()


# --- Подготовка входов ---------------------------------------------------------


def render_changes(changes: List[StructuredChange]) -> str:
    return "\n".join(
        f"- [{c.action.value}] {c.entity_type.value} {c.entity_name} ({c.file}): {c.text}"
        for c in changes
    )


def _render_commit(commit: CommitInfo) -> str:
    return commit_header(commit.type.value, commit.scope, commit.message)


def render_branch(branch_name: str, changes: List[BranchChange]) -> str:
    parts = [f"Ветка: {branch_name}"]
    for stage in sorted(changes, key=lambda c: c.sequence_number):
        commit_line = _render_commit(stage.commit) if stage.commit else "нет"
        parts.append(
            f"\nЭтап {stage.sequence_number}\n"
            f"Коммит: {commit_line}\n"
            f"Изменения:\n{render_changes(stage.structured_changes)}"
        )
    return "\n".join(parts)


# --- Вызовы LLM ----------------------------------------------------------------

_LIMIT_INFO_RE = re.compile(r"Limit \d+, Requested \d+")


def _limit_info(exc: Exception) -> str:
    """Достаёт из ответа Groq 'Limit N, Requested M' (без идентификаторов организации)."""
    match = _LIMIT_INFO_RE.search(str(exc))
    return f" ({match.group(0)})" if match else ""


def _retry_after(exc: Exception) -> Optional[float]:
    headers = getattr(getattr(exc, "response", None), "headers", None)
    value = headers.get("retry-after") if headers is not None else None
    if value is None:
        return None
    try:
        return float(str(value).strip().rstrip("s"))
    except ValueError:
        return None


def _classify(exc: Exception) -> Optional[Classified]:
    """Сопоставляет исключение коду GenerationError. None — неожиданный сбой (nack в консьюмере)."""
    if isinstance(exc, openai.RateLimitError):
        return Classified(
            GenerationError(
                PROVIDER_UNAVAILABLE, f"provider rate limit exceeded{_limit_info(exc)}"
            ),
            retryable=True,
            wait=_retry_after(exc),
        )
    if isinstance(exc, openai.APIConnectionError):  # включает APITimeoutError
        return Classified(
            GenerationError(
                PROVIDER_UNAVAILABLE,
                f"provider connection failed: {type(exc).__name__}",
            ),
            retryable=True,
        )
    if isinstance(exc, openai.InternalServerError):
        return Classified(
            GenerationError(
                PROVIDER_UNAVAILABLE, f"provider error: HTTP {exc.status_code}"
            ),
            retryable=True,
        )
    if isinstance(exc, openai.APIStatusError):
        if exc.status_code == 413:
            return Classified(
                GenerationError(
                    INTERNAL_ERROR,
                    f"request exceeds provider token limit{_limit_info(exc)}",
                ),
                retryable=False,
            )
        return Classified(
            GenerationError(
                INTERNAL_ERROR, f"provider rejected the request: HTTP {exc.status_code}"
            ),
            retryable=False,
        )
    if isinstance(
        exc, ValueError
    ):  # pydantic.ValidationError, битый JSON, пустой ответ
        return Classified(
            GenerationError(
                INVALID_PROVIDER_RESPONSE,
                f"model response failed validation: {_describe_validation_error(exc)}",
            ),
            retryable=True,
        )
    return None


def _describe_validation_error(exc: ValueError) -> str:
    """Первая ошибка валидации в виде 'поле: причина' (без входных данных)."""
    errors = getattr(exc, "errors", None)
    if callable(errors):
        try:
            first = errors()[0]
            location = ".".join(str(part) for part in first["loc"]) or "response"
            return f"{location}: {first['msg']}"[:200]
        except Exception:
            pass
    text = str(exc).strip()
    return (text.splitlines()[0] if text else "invalid response")[:200]


def _check_input_size(user_content: str) -> None:
    """Отсекает заведомо слишком большой вход до обращения к провайдеру."""
    tokens = estimate_tokens(user_content, BYTES_PER_TOKEN) + PROMPT_OVERHEAD_TOKENS
    if tokens > MAX_INPUT_TOKENS:
        raise GenerationError(
            INTERNAL_ERROR,
            f"input is about {tokens} tokens, configured limit is {MAX_INPUT_TOKENS}",
        )


def _call_llm(
    system_prompt: str,
    user_content: str,
    temperature: float,
    max_tokens: int,
    timeout: float,
) -> str:
    kwargs = dict(
        model=MODEL_NAME,
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ],
        temperature=temperature,
        max_tokens=max_tokens,
        response_format={"type": "json_object"},
        timeout=timeout,
    )
    if REASONING_EFFORT:
        kwargs["extra_body"] = {"reasoning_effort": REASONING_EFFORT}

    response = client.chat.completions.create(**kwargs)

    usage = getattr(response, "usage", None)
    if usage is not None:
        logger.info(
            "llm usage: prompt_tokens=%s completion_tokens=%s",
            usage.prompt_tokens,
            usage.completion_tokens,
        )

    if not response.choices:
        # Провайдер вернул 200, но без вариантов ответа: считаем ответ невалидным.
        raise ValueError("model returned no choices")
    choice = response.choices[0]

    if choice.finish_reason == "length":
        # Ответ обрезан по max_tokens: повтор даст то же самое.
        raise GenerationError(
            INVALID_PROVIDER_RESPONSE,
            f"model output was cut off at max_tokens={max_tokens}",
        )
    if not choice.message.content:
        raise ValueError("model returned an empty response")
    return choice.message.content


def _generate(
    system_prompt: str,
    user_content: str,
    temperature: float,
    max_tokens: int,
    parse: Callable[[str], T],
) -> T:
    """Вызов LLM + разбор ответа с повторами. Бросает GenerationError для ожидаемых сбоев."""
    _check_input_size(user_content)

    def attempt(timeout: float) -> T:
        return parse(
            _call_llm(system_prompt, user_content, temperature, max_tokens, timeout)
        )

    return run_with_retries(
        attempt,
        _classify,
        max_retries=LLM_MAX_RETRIES,
        deadline_seconds=GENERATION_DEADLINE_SECONDS,
        backoff_seconds=RETRY_BACKOFF_SECONDS,
        attempt_timeout=LLM_TIMEOUT_SECONDS,
        logger=logger,
    )


def _verify_entities(changes: List[StructuredChange], raw_diff: str) -> None:
    """Каждое entity_name должно встречаться в diff (регистр не важен)."""
    if VERIFY_ENTITY_NAMES == "off":
        return
    haystack = raw_diff.lower()
    missing = [c.entity_name for c in changes if c.entity_name.lower() not in haystack]
    if not missing:
        return
    listed = ", ".join(missing[:5])
    if VERIFY_ENTITY_NAMES == "strict":
        raise ValueError(f"entity_name not found in diff: {listed}")
    logger.warning("entity_name not found in diff: %s", listed)


def _analysis_parser(raw_diff: str) -> Callable[[str], List[StructuredChange]]:
    def parse(content: str) -> List[StructuredChange]:
        data = json.loads(content)  # JSONDecodeError — ValueError, будет повтор
        if isinstance(data, list):  # допускаем голый массив вместо {"changes": [...]}
            data = {"changes": data}
        if isinstance(data, dict) and data.get("changes") == []:
            # Модель сознательно вернула пустой список — повтор даст то же самое.
            raise GenerationError(
                INVALID_PROVIDER_RESPONSE,
                "no meaningful changes found in the diff (model returned an empty list)",
            )
        changes = AnalysisLLMOutput.model_validate(data).changes
        _verify_entities(changes, raw_diff)
        return changes

    return parse


def analyze_git_diff(raw_diff: str) -> List[StructuredChange]:
    """Задача 1. Возвращает голый список structured_changes."""
    return _generate(
        DIFF_ANALYSIS_PROMPT,
        f"raw_diff:\n{raw_diff}",
        temperature=0.1,
        max_tokens=MAX_OUTPUT_TOKENS_ANALYSIS,
        parse=_analysis_parser(raw_diff),
    )


def generate_commit_message(changes: List[StructuredChange]) -> CommitResponse:
    """Задача 2. Вход — structured_changes одного этапа (как в commit.request)."""
    return _generate(
        COMMIT_PROMPT,
        f"Изменения:\n{render_changes(changes)}",
        temperature=0.2,
        max_tokens=MAX_OUTPUT_TOKENS_COMMIT,
        parse=CommitResponse.model_validate_json,
    )


def generate_pull_request(
    branch_name: str, changes: List[BranchChange]
) -> PullRequestResponse:
    """Задача 3. Вход — branch_name и changes (как в pull_request.request)."""
    return _generate(
        PR_PROMPT,
        render_branch(branch_name, changes),
        temperature=0.2,
        max_tokens=MAX_OUTPUT_TOKENS_PR,
        parse=PullRequestResponse.model_validate_json,
    )
