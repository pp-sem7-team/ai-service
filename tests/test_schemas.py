import pytest

pytest.importorskip("pydantic")
from pydantic import ValidationError

from app.schemas import (
    AnalysisLLMOutput,
    CommitResponse,
    EntityType,
    PullRequestResponse,
    StructuredChange,
)

CHANGE = {
    "action": "Added",
    "text": "Добавлена функция ListUsersByEmail",
    "entity_type": "Function",
    "entity_name": "ListUsersByEmail",
    "file": "internal/user/repository.go",
}


def test_structured_change_ok_and_normalized():
    c = StructuredChange(**CHANGE)
    assert c.action.value == "added"
    assert c.entity_type is EntityType.FUNCTION


def test_unknown_entity_type_becomes_other():
    assert StructuredChange(**{**CHANGE, "entity_type": "widget"}).entity_type is EntityType.OTHER


@pytest.mark.parametrize("missing", ["action", "text", "entity_type", "entity_name", "file"])
def test_all_change_fields_required(missing):
    data = {k: v for k, v in CHANGE.items() if k != missing}
    with pytest.raises(ValidationError):
        StructuredChange(**data)


def test_empty_analysis_is_invalid():
    with pytest.raises(ValidationError):
        AnalysisLLMOutput.model_validate_json('{"changes": []}')


def test_commit_scope_nullable_and_normalized():
    c = CommitResponse.model_validate_json('{"type": "feat", "scope": null, "message": "Add search."}')
    assert c.scope is None and c.message == "add search"


def test_commit_header_too_long():
    with pytest.raises(ValidationError):
        CommitResponse(type="feat", scope="user", message="x" * 70)


def test_commit_type_must_be_known():
    with pytest.raises(ValidationError):
        CommitResponse(type="feature", scope="user", message="add search")


def test_pull_request_ok():
    pr = PullRequestResponse(
        title="implement user service",
        description="Реализован сервис.\n\nuser:\n- Добавлена функция ListUsersByEmail",
    )
    assert pr.title == "Implement user service"
