import json
import uuid

import pytest

from app.broker.handlers import Action, CommandHandler, Generators, ResultCache
from app.errors import INVALID_PROVIDER_RESPONSE, GenerationError
from app.schemas import CommitResponse, PullRequestResponse, StructuredChange

CHANGE = {
    "action": "added",
    "text": "Добавлена функция runMigrations",
    "entity_type": "function",
    "entity_name": "runMigrations",
    "file": "internal/database/postgres.go",
}


def uid():
    return str(uuid.uuid4())


def body(**kw):
    return json.dumps(kw).encode()


class Calls:
    def __init__(self):
        self.n = 0

    def analyze(self, raw_diff):
        self.n += 1
        return [StructuredChange(**CHANGE)]

    def commit(self, changes):
        self.n += 1
        return CommitResponse(type="feat", scope=None, message="add migrations")

    def pull_request(self, branch, changes):
        self.n += 1
        return PullRequestResponse(title="Add migrations", description="Добавлены миграции.\n\ndatabase:\n- Добавлена runMigrations")


def make(calls=None, cache=True):
    calls = calls or Calls()
    gen = Generators(calls.analyze, calls.commit, calls.pull_request)
    return CommandHandler(gen, ResultCache(60, 10) if cache else None), calls


def test_analysis_done_is_bare_array():
    h, _ = make()
    aid = uid()
    out = h.handle("analysis.request", uid(), body(analysis_id=aid, raw_diff="diff"))
    assert out.action is Action.PUBLISH and out.result_key == "analysis.result"
    assert out.payload["analysis_id"] == aid and out.payload["status"] == "done"
    assert isinstance(out.payload["structured_changes"], list)
    assert out.payload["structured_changes"][0]["entity_name"] == "runMigrations"
    assert "error" not in out.payload


def test_commit_done_has_null_scope():
    h, _ = make()
    cid = uid()
    out = h.handle("commit.request", uid(), body(commit_id=cid, structured_changes=[CHANGE]))
    assert out.payload == {"commit_id": cid, "status": "done", "type": "feat", "scope": None, "message": "add migrations"}


def test_pull_request_done():
    h, _ = make()
    pid = uid()
    req = body(pull_request_id=pid, branch_name="feature/x",
               changes=[{"sequence_number": 1, "structured_changes": [CHANGE], "commit": None}])
    out = h.handle("pull_request.request", uid(), req)
    assert out.result_key == "pull_request.result"
    assert out.payload["status"] == "done" and out.payload["title"] == "Add migrations"


def test_generation_error_becomes_failed_result():
    calls = Calls()
    calls.analyze = lambda d: (_ for _ in ()).throw(GenerationError(INVALID_PROVIDER_RESPONSE, "bad"))
    h, _ = make(calls)
    aid = uid()
    out = h.handle("analysis.request", uid(), body(analysis_id=aid, raw_diff="d"))
    assert out.action is Action.PUBLISH
    assert out.payload == {"analysis_id": aid, "status": "failed",
                           "error": {"code": "invalid_provider_response", "message": "bad"}}


def test_unexpected_error_is_retry():
    calls = Calls()
    calls.analyze = lambda d: 1 / 0
    h, _ = make(calls)
    out = h.handle("analysis.request", uid(), body(analysis_id=uid(), raw_diff="d"))
    assert out.action is Action.RETRY


@pytest.mark.parametrize("raw", [b"not json", b"[]", body(raw_diff="x"), body(analysis_id="nope", raw_diff="x")])
def test_unanswerable_command_is_rejected(raw):
    h, _ = make()
    assert h.handle("analysis.request", uid(), raw).action is Action.REJECT


def test_missing_message_id_or_unknown_key_is_rejected():
    h, _ = make()
    good = body(analysis_id=uid(), raw_diff="d")
    assert h.handle("analysis.request", None, good).action is Action.REJECT
    assert h.handle("other.request", uid(), good).action is Action.REJECT


@pytest.mark.parametrize("raw_diff", ["", "   ", None, 5])
def test_invalid_payload_is_failed_internal_error(raw_diff):
    h, calls = make()
    out = h.handle("analysis.request", uid(), body(analysis_id=uid(), raw_diff=raw_diff))
    assert out.payload["status"] == "failed" and out.payload["error"]["code"] == "internal_error"
    assert calls.n == 0


def test_empty_structured_changes_for_commit_is_failed():
    h, _ = make()
    out = h.handle("commit.request", uid(), body(commit_id=uid(), structured_changes=[]))
    assert out.payload["status"] == "failed"


def test_duplicate_delivery_uses_cache():
    h, calls = make()
    mid, aid = uid(), uid()
    first = h.handle("analysis.request", mid, body(analysis_id=aid, raw_diff="d"))
    second = h.handle("analysis.request", mid, body(analysis_id=aid, raw_diff="d"))
    assert calls.n == 1 and first.payload == second.payload


def test_cache_ttl_and_size():
    t = [0.0]
    c = ResultCache(10, 2, monotonic=lambda: t[0])
    c.put("a", (1,)); c.put("b", (2,)); c.put("c", (3,))
    assert c.get("a") is None and c.get("b") == (2,)
    t[0] = 11
    assert c.get("b") is None
