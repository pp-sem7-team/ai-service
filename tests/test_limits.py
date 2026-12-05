from app.limits import estimate_tokens


def test_estimate_uses_utf8_bytes():
    assert estimate_tokens("a" * 240, 2.4) == 100
    assert estimate_tokens("а" * 120, 2.4) == 100  # кириллица: 2 байта на символ


def test_estimate_rounds_up():
    assert estimate_tokens("abc", 2.4) == 2
