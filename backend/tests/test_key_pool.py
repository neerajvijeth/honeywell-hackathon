"""Tests for the LRU-with-cooldown Groq key rotation pool
(app.agents.key_pool), introduced when AEGIS was scoped down to a single
managed zone: the pool repurposes whichever GROQ_API_KEY_ZONE_N slots are
filled in as one shared rotation pool for that zone."""
import app.agents.key_pool as key_pool_mod
from app.agents.key_pool import KeyPool


def test_acquire_returns_least_recently_used_key():
    pool = KeyPool(["a", "b", "c"])
    assert pool.acquire() == "a"
    assert pool.acquire() == "b"
    assert pool.acquire() == "c"
    assert pool.acquire() == "a"  # wrapped back around


def test_failed_key_enters_cooldown_and_is_skipped(monkeypatch):
    t = [1000.0]
    monkeypatch.setattr(key_pool_mod.time, "time", lambda: t[0])

    pool = KeyPool(["a", "b", "c"])
    assert pool.acquire() == "a"
    pool.report_failure("a")

    # "a" is cooling down — the next two acquires should skip it entirely.
    assert pool.acquire() == "b"
    assert pool.acquire() == "c"
    # Back around to "a" again, but it's still in cooldown — must be skipped.
    assert pool.acquire() == "b"


def test_key_returns_to_rotation_after_cooldown_expires(monkeypatch):
    t = [1000.0]
    monkeypatch.setattr(key_pool_mod.time, "time", lambda: t[0])

    pool = KeyPool(["a", "b"])
    pool.acquire()  # "a"
    pool.report_failure("a")

    t[0] += key_pool_mod.GROQ_KEY_POOL_COOLDOWN_SECONDS + 1
    # Rotation order is b, a, b, a, ... after the first acquire; once "a"'s
    # cooldown has expired it must be offered again on its turn.
    seen = {pool.acquire() for _ in range(4)}
    assert seen == {"a", "b"}


def test_report_success_clears_cooldown(monkeypatch):
    t = [1000.0]
    monkeypatch.setattr(key_pool_mod.time, "time", lambda: t[0])

    pool = KeyPool(["a", "b"])
    pool.acquire()  # "a"
    pool.report_failure("a")
    pool.report_success("a")  # immediately un-cools it

    # "a" should be eligible again right away, no need to wait out the cooldown.
    seen = {pool.acquire() for _ in range(4)}
    assert seen == {"a", "b"}


def test_all_keys_in_cooldown_fails_open(monkeypatch):
    t = [1000.0]
    monkeypatch.setattr(key_pool_mod.time, "time", lambda: t[0])

    pool = KeyPool(["a", "b"])
    pool.report_failure("a")
    pool.report_failure("b")

    # Every key is cooling down — must still return a key, never raise.
    result = pool.acquire()
    assert result in ("a", "b")


def test_two_pools_do_not_share_state():
    pool1 = KeyPool(["a", "b"])
    pool2 = KeyPool(["a", "b"])

    pool1.report_failure("a")

    # pool2's "a" must be unaffected by pool1's failure report.
    assert pool2.acquire() == "a"
