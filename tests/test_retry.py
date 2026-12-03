import pytest

from app.errors import INTERNAL_ERROR, INVALID_PROVIDER_RESPONSE, PROVIDER_UNAVAILABLE, GenerationError
from app.retry import Classified, run_with_retries


class Clock:
    def __init__(self):
        self.t = 0.0
        self.slept = []

    def monotonic(self):
        return self.t

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.t += seconds


class Transient(Exception):
    pass


def classify(exc):
    if isinstance(exc, Transient):
        return Classified(GenerationError(PROVIDER_UNAVAILABLE, "provider down"), retryable=True,
                          wait=getattr(exc, "wait", None))
    if isinstance(exc, ValueError):
        return Classified(GenerationError(INTERNAL_ERROR, "rejected"), retryable=False)
    return None  # неожиданная ошибка


def run(call, clock, **kw):
    params = dict(max_retries=2, deadline_seconds=240, backoff_seconds=2, attempt_timeout=60)
    params.update(kw)
    return run_with_retries(call, classify, sleep=clock.sleep, monotonic=clock.monotonic, **params)


def test_success_first_try():
    clock = Clock()
    assert run(lambda timeout: "ok", clock) == "ok"
    assert clock.slept == []


def test_retry_then_success_uses_backoff():
    clock, calls = Clock(), []

    def call(timeout):
        calls.append(timeout)
        if len(calls) == 1:
            raise Transient()
        return "ok"

    assert run(call, clock) == "ok"
    assert clock.slept == [2]


def test_retry_after_from_provider_is_used():
    clock, calls = Clock(), []

    def call(timeout):
        calls.append(timeout)
        if len(calls) == 1:
            err = Transient()
            err.wait = 7.5
            raise err
        return "ok"

    assert run(call, clock) == "ok"
    assert clock.slept == [7.5]


def test_exhausted_attempts_raise_generation_error_with_backoff_growth():
    clock, calls = Clock(), []

    def call(timeout):
        calls.append(1)
        raise Transient()

    with pytest.raises(GenerationError) as ei:
        run(call, clock)
    assert len(calls) == 3
    assert clock.slept == [2, 4]
    assert ei.value.code == PROVIDER_UNAVAILABLE
    assert "attempt 3/3" in ei.value.message


def test_non_retryable_fails_immediately():
    clock, calls = Clock(), []

    def call(timeout):
        calls.append(1)
        raise ValueError("bad request")

    with pytest.raises(GenerationError) as ei:
        run(call, clock)
    assert len(calls) == 1 and clock.slept == []
    assert ei.value.code == INTERNAL_ERROR


def test_unexpected_exception_is_reraised_unchanged():
    clock = Clock()

    def call(timeout):
        raise KeyError("boom")

    with pytest.raises(KeyError):
        run(call, clock)


def test_generation_error_from_call_is_not_retried():
    clock, calls = Clock(), []

    def call(timeout):
        calls.append(1)
        raise GenerationError(INVALID_PROVIDER_RESPONSE, "cut off")

    with pytest.raises(GenerationError) as ei:
        run(call, clock)
    assert len(calls) == 1
    assert ei.value.code == INVALID_PROVIDER_RESPONSE


def test_wait_longer_than_remaining_deadline_fails_without_sleeping():
    clock, calls = Clock(), []

    def call(timeout):
        calls.append(1)
        err = Transient()
        err.wait = 30
        raise err

    with pytest.raises(GenerationError) as ei:
        run(call, clock, deadline_seconds=10)
    assert len(calls) == 1 and clock.slept == []
    assert ei.value.code == PROVIDER_UNAVAILABLE


def test_attempt_timeout_is_capped_by_remaining_deadline():
    clock, timeouts = Clock(), []

    def call(timeout):
        timeouts.append(timeout)
        if len(timeouts) == 1:
            err = Transient()
            err.wait = 50
            raise err
        return "ok"

    assert run(call, clock, deadline_seconds=100, attempt_timeout=60) == "ok"
    assert timeouts == [60, 50]
