"""Чистые функции нормализации и проверки полей, которые возвращает LLM.

Модуль намеренно не зависит от pydantic: схемы в app/schemas.py вызывают
эти функции из валидаторов, а сами функции легко тестируются отдельно.
Правила здесь — источник истины для AI_OUTPUT.md.
"""
import re
from typing import Optional

COMMIT_HEADER_MAX_LEN = 72   # type(scope): message целиком
PR_TITLE_MAX_LEN = 72
SCOPE_MAX_LEN = 32
CHANGE_TEXT_MAX_LEN = 400

_CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]")
_SCOPE_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_EMPTY_SCOPES = {"", "null", "none", "n/a", "na", "general", "misc"}
_GROUP_HEADER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_./-]*:$")
_BULLET_RE = re.compile(r"^- \S")
_ALT_BULLET_RE = re.compile(r"^(?:\*|•)\s+")


def has_cyrillic(value: str) -> bool:
    return bool(_CYRILLIC_RE.search(value))


# --- structured_changes ---------------------------------------------------

def normalize_change_text(raw: str) -> str:
    """Описание пункта: одна строка, на русском, без точки в конце."""
    value = " ".join(raw.split()).rstrip(". ").strip()
    if not value:
        raise ValueError("text must not be empty")
    if len(value) > CHANGE_TEXT_MAX_LEN:
        raise ValueError(f"text is longer than {CHANGE_TEXT_MAX_LEN} characters")
    if not has_cyrillic(value):
        raise ValueError("text must be written in Russian")
    return value


def normalize_identifier(raw: str, field: str) -> str:
    """entity_name / file: непустая строка в одну строку."""
    value = raw.strip()
    if not value:
        raise ValueError(f"{field} must not be empty")
    if "\n" in value or "\r" in value:
        raise ValueError(f"{field} must be a single line")
    return value


# --- commit ---------------------------------------------------------------

def normalize_scope(raw: Optional[str]) -> Optional[str]:
    """scope: kebab-case латиницей, до 32 символов, либо None."""
    if raw is None:
        return None
    value = re.sub(r"[\s_]+", "-", raw.strip().lower()).strip("-")
    if value in _EMPTY_SCOPES:
        return None
    if len(value) > SCOPE_MAX_LEN:
        raise ValueError(f"scope is longer than {SCOPE_MAX_LEN} characters")
    if not _SCOPE_RE.match(value):
        raise ValueError("scope must be lowercase kebab-case (a-z, 0-9, '-')")
    return value


def normalize_commit_message(raw: str) -> str:
    """message: одна строка, английский, без точки в конце, с маленькой буквы."""
    value = raw.strip()
    if "\n" in value or "\r" in value:
        raise ValueError("message must be a single line")
    value = value.rstrip(". ").strip()
    if not value:
        raise ValueError("message must not be empty")
    if has_cyrillic(value):
        raise ValueError("message must be written in English")
    # Первая буква строчная, кроме аббревиатур (API, HTTP, JWT ...)
    if value[0].isupper() and (len(value) == 1 or not value[1].isupper()):
        value = value[0].lower() + value[1:]
    return value


def commit_header(commit_type: str, scope: Optional[str], message: str) -> str:
    prefix = f"{commit_type}({scope})" if scope else commit_type
    return f"{prefix}: {message}"


def check_commit_header_length(commit_type: str, scope: Optional[str], message: str) -> None:
    header = commit_header(commit_type, scope, message)
    if len(header) > COMMIT_HEADER_MAX_LEN:
        raise ValueError(
            f"commit header is {len(header)} characters, limit is {COMMIT_HEADER_MAX_LEN}"
        )


# --- pull request ---------------------------------------------------------

def normalize_pr_title(raw: str) -> str:
    """title: одна строка, английский, imperative, с большой буквы, без точки."""
    value = raw.strip()
    if "\n" in value or "\r" in value:
        raise ValueError("title must be a single line")
    value = value.rstrip(". ").strip()
    if not value:
        raise ValueError("title must not be empty")
    if has_cyrillic(value):
        raise ValueError("title must be written in English")
    if len(value) > PR_TITLE_MAX_LEN:
        raise ValueError(f"title is longer than {PR_TITLE_MAX_LEN} characters")
    return value[0].upper() + value[1:]


def normalize_pr_description(raw: str) -> str:
    """description: русский текст строго в структуре

        <1-2 предложения о сути работы>

        <группа>:
        - пункт
        - пункт

        <группа>:
        - пункт

    Маркеры '*' и '•' приводятся к '-'. Любое другое отклонение — ошибка.
    """
    text = raw.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        raise ValueError("description must not be empty")
    if not has_cyrillic(text):
        raise ValueError("description must be written in Russian")

    lines = [_ALT_BULLET_RE.sub("- ", line.rstrip()) for line in text.split("\n")]
    if any("**" in line or line.lstrip().startswith("#") for line in lines):
        raise ValueError("description must not contain markdown headings or bold text")

    paragraphs = re.split(r"\n\s*\n", "\n".join(lines))
    summary, groups = paragraphs[0], paragraphs[1:]

    summary_lines = summary.split("\n")
    if any(_BULLET_RE.match(l) for l in summary_lines) or summary.rstrip().endswith(":"):
        raise ValueError("description must start with a short summary paragraph")
    if not groups:
        raise ValueError("description must contain at least one group of changes")

    for group in groups:
        glines = [l.rstrip() for l in group.split("\n")]
        if not _GROUP_HEADER_RE.match(glines[0]):
            raise ValueError(
                f"group header must look like 'module:' (latin, no spaces), got: {glines[0]!r}"
            )
        bullets = glines[1:]
        if not bullets or not all(_BULLET_RE.match(b) for b in bullets):
            raise ValueError(f"group {glines[0]!r} must contain only '- ' bullet lines")

    return "\n\n".join("\n".join(l.rstrip() for l in p.split("\n")) for p in paragraphs)
