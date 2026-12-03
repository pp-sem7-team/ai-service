import pytest

from app import validation as v


# --- structured_changes ---

def test_change_text_requires_russian():
    assert v.normalize_change_text("Добавлена  функция\nListUsers") == "Добавлена функция ListUsers"
    assert v.normalize_change_text("Добавлена функция ListUsers.") == "Добавлена функция ListUsers"
    with pytest.raises(ValueError):
        v.normalize_change_text("Added function ListUsers")
    with pytest.raises(ValueError):
        v.normalize_change_text("   ")


def test_identifier_must_be_single_line():
    assert v.normalize_identifier("  GetUser ", "entity_name") == "GetUser"
    with pytest.raises(ValueError):
        v.normalize_identifier("", "file")
    with pytest.raises(ValueError):
        v.normalize_identifier("a\nb", "file")


# --- commit ---

@pytest.mark.parametrize("raw,expected", [
    (None, None),
    ("user", "user"),
    ("Chat API", "chat-api"),
    ("chat_api", "chat-api"),
    ("null", None),
    ("General", None),
    ("", None),
])
def test_scope_normalization(raw, expected):
    assert v.normalize_scope(raw) == expected


@pytest.mark.parametrize("raw", ["user/service", "модуль", "a" * 33])
def test_scope_rejects_invalid(raw):
    with pytest.raises(ValueError):
        v.normalize_scope(raw)


def test_commit_message_normalization():
    assert v.normalize_commit_message("Add user search by email.") == "add user search by email"
    assert v.normalize_commit_message("API gateway routing") == "API gateway routing"
    with pytest.raises(ValueError):
        v.normalize_commit_message("добавить поиск")
    with pytest.raises(ValueError):
        v.normalize_commit_message("add search\n\nbody")
    with pytest.raises(ValueError):
        v.normalize_commit_message(" . ")


def test_commit_header_and_limit():
    assert v.commit_header("feat", "user", "add search") == "feat(user): add search"
    assert v.commit_header("fix", None, "handle nil") == "fix: handle nil"
    v.check_commit_header_length("feat", "user", "x" * 50)
    with pytest.raises(ValueError):
        v.check_commit_header_length("feat", "user", "x" * 70)


# --- pull request ---

def test_pr_title():
    assert v.normalize_pr_title("implement user service.") == "Implement user service"
    with pytest.raises(ValueError):
        v.normalize_pr_title("Реализовать сервис")
    with pytest.raises(ValueError):
        v.normalize_pr_title("x" * 73)


GOOD_DESCRIPTION = (
    "Реализован user service, позволяющий регистрировать пользователей.\n\n"
    "user:\n- Добавлена функция ListUsersByEmail\n- В метод GetUser добавлена проверка прав\n\n"
    "db:\n- Добавлена миграция для таблицы users"
)


def test_pr_description_valid_is_unchanged():
    assert v.normalize_pr_description(GOOD_DESCRIPTION) == GOOD_DESCRIPTION


def test_pr_description_alt_bullets_are_normalized():
    raw = GOOD_DESCRIPTION.replace("- ", "* ")
    assert v.normalize_pr_description(raw) == GOOD_DESCRIPTION


@pytest.mark.parametrize("raw", [
    "Реализован сервис без групп.",
    "Реализован сервис.\n\nПользователи:\n- Пункт",           # заголовок не латиницей
    "Реализован сервис.\n\nuser:\nПункт без маркера",
    "Реализован сервис.\n\n## user\n- Пункт",
    "- Пункт\n\nuser:\n- Пункт",                               # нет вводного абзаца
    "Implemented a service.\n\nuser:\n- Added function",       # не на русском
])
def test_pr_description_rejects_bad_structure(raw):
    with pytest.raises(ValueError):
        v.normalize_pr_description(raw)
