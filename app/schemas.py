"""Схемы данных AI-сервиса.

Форматы ниже — то, что AI-сервис кладёт в payload результатов RabbitMQ
(`analysis.result`, `commit.result`, `pull_request.result`) и что описано в AI_OUTPUT.md.
"""
from enum import Enum
from typing import List, Optional

from pydantic import BaseModel, Field, field_validator, model_validator

from app import validation as v


# --- Перечисления -----------------------------------------------------------

class ActionType(str, Enum):
    ADDED = "added"
    CHANGED = "changed"
    REMOVED = "removed"


class CommitType(str, Enum):
    FEAT = "feat"
    FIX = "fix"
    REFACTOR = "refactor"
    PERF = "perf"
    DOCS = "docs"
    TEST = "test"
    STYLE = "style"
    CHORE = "chore"


class EntityType(str, Enum):
    FUNCTION = "function"
    METHOD = "method"
    CLASS = "class"
    STRUCT = "struct"
    INTERFACE = "interface"
    ENUM = "enum"
    DTO = "dto"
    TYPE = "type"
    CONSTANT = "constant"
    VARIABLE = "variable"
    FIELD = "field"
    ENDPOINT = "endpoint"
    MIGRATION = "migration"
    CONFIG = "config"
    DEPENDENCY = "dependency"
    TEST = "test"
    DOCUMENTATION = "documentation"
    FILE = "file"
    OTHER = "other"


# --- Задача 1: structured_changes ------------------------------------------

class StructuredChange(BaseModel):
    """Один пункт анализа diff — одно логически цельное изменение."""

    action: ActionType = Field(..., description="Тип изменения: added, changed, removed")
    text: str = Field(..., description="Описание пункта на русском языке, одна строка")
    entity_type: EntityType = Field(..., description="Тип сущности; неизвестные значения приводятся к 'other'")
    entity_name: str = Field(..., description="Точное имя сущности, как в diff")
    file: str = Field(..., description="Путь к файлу без префиксов a/ и b/")

    @field_validator("action", mode="before")
    @classmethod
    def _action(cls, value):
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("entity_type", mode="before")
    @classmethod
    def _entity_type(cls, value):
        if isinstance(value, str):
            value = value.strip().lower()
            if value not in {e.value for e in EntityType}:
                return EntityType.OTHER
        return value

    @field_validator("text")
    @classmethod
    def _text(cls, value: str) -> str:
        return v.normalize_change_text(value)

    @field_validator("entity_name")
    @classmethod
    def _entity_name(cls, value: str) -> str:
        return v.normalize_identifier(value, "entity_name")

    @field_validator("file")
    @classmethod
    def _file(cls, value: str) -> str:
        return v.normalize_identifier(value, "file")


# Что уходит в analysis.result.structured_changes и приходит обратно в commit.request /
# pull_request.request: голый массив, без обёртки.
StructuredChanges = List[StructuredChange]


class AnalysisLLMOutput(BaseModel):
    """Внутренний формат ответа LLM (json_object-режим требует объект в корне).

    Наружу не отдаётся: консьюмер берёт `.changes` и публикует голый массив.
    Пустой список считается невалидным ответом (-> status: failed).
    """

    changes: List[StructuredChange] = Field(..., min_length=1)


# --- Задача 2: коммит ---------------------------------------------------------

class CommitResponse(BaseModel):
    type: CommitType = Field(..., description="Тип коммита (Conventional Commits)")
    scope: Optional[str] = Field(None, description="kebab-case на английском или null")
    message: str = Field(..., description="Описание на английском, imperative, без префикса type(scope):")

    @field_validator("type", mode="before")
    @classmethod
    def _type(cls, value):
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("scope", mode="before")
    @classmethod
    def _scope(cls, value):
        if value is None:
            return None
        if not isinstance(value, str):
            raise ValueError("scope must be a string or null")
        return v.normalize_scope(value)

    @field_validator("message")
    @classmethod
    def _message(cls, value: str) -> str:
        return v.normalize_commit_message(value)

    @model_validator(mode="after")
    def _header_length(self):
        v.check_commit_header_length(self.type.value, self.scope, self.message)
        return self


class CommitInfo(BaseModel):
    """Актуальный коммит этапа во входе PR. Мягкая схема: текст мог быть отредактирован пользователем."""

    type: CommitType
    scope: Optional[str] = None
    message: str


# --- Задача 3: Pull Request ---------------------------------------------------

class BranchChange(BaseModel):
    """Один этап ветки во входе pull_request.request."""

    sequence_number: int
    structured_changes: List[StructuredChange]
    commit: Optional[CommitInfo] = None


class PullRequestResponse(BaseModel):
    title: str = Field(..., description="Английский, imperative mood, до 72 символов")
    description: str = Field(..., description="Русский: краткая суть + пункты, сгруппированные по модулям")

    @field_validator("title")
    @classmethod
    def _title(cls, value: str) -> str:
        return v.normalize_pr_title(value)

    @field_validator("description")
    @classmethod
    def _description(cls, value: str) -> str:
        return v.normalize_pr_description(value)
