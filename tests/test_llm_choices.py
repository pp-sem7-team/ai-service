from types import SimpleNamespace

import pytest

from app.services import llm


def test_empty_choices_is_invalid_response(monkeypatch):
    fake = SimpleNamespace(
        usage=None,
        choices=[],
    )
    monkeypatch.setattr(llm.client.chat.completions, "create", lambda **kw: fake)
    with pytest.raises(ValueError, match="no choices"):
        llm._call_llm("sys", "user", 0.1, 100, 10)


def test_empty_choices_end_to_end_is_failed(monkeypatch):
    from app.errors import INVALID_PROVIDER_RESPONSE, GenerationError

    fake = SimpleNamespace(usage=None, choices=[])
    monkeypatch.setattr(llm.client.chat.completions, "create", lambda **kw: fake)
    monkeypatch.setattr(llm, "LLM_MAX_RETRIES", 0)
    with pytest.raises(GenerationError) as exc:
        llm.generate_commit_message([])  # пустой список допустим для рендера
    assert exc.value.code == INVALID_PROVIDER_RESPONSE
