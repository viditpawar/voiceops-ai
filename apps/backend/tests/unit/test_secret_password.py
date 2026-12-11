import pytest

from voiceops.db.secret_password import SecretPassword, parse_password


def test_parses_rds_managed_json_and_plain_strings():
    assert parse_password('{"username": "voiceops", "password": "s3cr3t"}') == "s3cr3t"
    assert parse_password("plain-value") == "plain-value"
    with pytest.raises(ValueError):
        parse_password('{"username": "voiceops"}')


def test_caches_then_rereads_after_ttl_or_invalidation():
    values = iter(["one", "two", "three"])
    now = [0.0]
    pw = SecretPassword(lambda: next(values), ttl_seconds=60, clock=lambda: now[0])
    assert pw.get() == "one"
    now[0] += 30
    assert pw.get() == "one"  # cached
    now[0] += 31
    assert pw.get() == "two"  # rotated value picked up after the TTL
    pw.invalidate()
    assert pw.get() == "three"  # e.g. after an authentication failure
