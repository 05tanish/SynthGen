"""Tests for Redis event-driven job queue and hot-read caching (Neon CU-hr reduction)."""

from types import SimpleNamespace
import pytest
from sqlalchemy.exc import OperationalError

from app.api.routes import health
from app.cache import cache_service, job_queue
from app.cache.cache_service import CacheService


class FakeRedis:
    def __init__(self):
        self.store = {}
        self.ttls = {}
        self.lists = {}

    def ping(self):
        return True

    def get(self, key):
        return self.store.get(key)

    def setex(self, key, ttl, value):
        self.store[key] = value
        self.ttls[key] = ttl
        return True

    def delete(self, *keys):
        removed = 0
        for k in keys:
            if k in self.store:
                del self.store[k]
                removed += 1
        return removed

    def rpush(self, key, value):
        self.lists.setdefault(key, []).append(value)
        return len(self.lists[key])

    def lpop(self, key):
        items = self.lists.get(key) or []
        return items.pop(0) if items else None

    def keys(self, pattern):
        prefix = pattern.rstrip("*")
        return [k for k in self.store if k.startswith(prefix)]


def test_job_queue_enqueues_and_dequeues_via_redis_without_db(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr(job_queue, "is_redis_configured", lambda: True)
    monkeypatch.setattr(job_queue, "get_redis_client", lambda: fake)
    job_queue._local_queue.clear()

    assert job_queue.enqueue_job(101) is True
    assert fake.lists[job_queue.PENDING_QUEUE_KEY] == ["101"]

    got = job_queue.dequeue_job(timeout_seconds=1.0)
    assert got == 101
    assert fake.lists[job_queue.PENDING_QUEUE_KEY] == []


def test_job_queue_cancel_flag_roundtrip(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr(job_queue, "is_redis_configured", lambda: True)
    monkeypatch.setattr(job_queue, "get_redis_client", lambda: fake)

    assert job_queue.is_job_cancelled_cached(55) is False
    job_queue.mark_job_cancelled(55)
    assert job_queue.is_job_cancelled_cached(55) is True


def test_cache_service_hot_read_caches_and_ttls(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr(cache_service, "get_redis_client", lambda: fake)

    # User auth cache
    CacheService.set_user_auth(7, {"id": 7, "email": "a@example.com"}, ttl_seconds=300)
    assert CacheService.get_user_auth(7)["email"] == "a@example.com"
    CacheService.invalidate_user_auth(7)
    assert CacheService.get_user_auth(7) is None

    # Job status TTL differs for active vs terminal state
    CacheService.set_job_status(1, {"id": 1, "status": "running"})
    assert fake.ttls["job_status:1"] == 15
    CacheService.set_job_status(2, {"id": 2, "status": "completed"})
    assert fake.ttls["job_status:2"] == 3600
    assert CacheService.get_job_status(2)["status"] == "completed"
    CacheService.invalidate_job_status(2, dataset_id=9)
    assert CacheService.get_job_status(2) is None

    # Dataset list cache & invalidation
    CacheService.set_datasets_list(7, 0, 100, [{"id": 1}])
    assert CacheService.get_datasets_list(7, 0, 100) == [{"id": 1}]
    CacheService.invalidate_user_datasets(7)
    assert CacheService.get_datasets_list(7, 0, 100) is None


def test_health_check_uses_cached_db_status_without_waking_db(monkeypatch):
    fake = FakeRedis()
    fake.setex("health:db_status", 300, "connected")
    monkeypatch.setattr(health, "get_redis_client", lambda: fake)
    monkeypatch.setattr(cache_service, "get_redis_client", lambda: fake)

    def fail_if_called():
        raise AssertionError("SessionLocal should NOT be called when DB health is cached!")

    import app.db.database as db_mod
    monkeypatch.setattr(db_mod, "SessionLocal", fail_if_called)

    res = health.health_check(deep=False)
    assert res["status"] == "healthy"
    assert res["services"]["database"] == "connected"
    assert res["services"]["database_check_cached"] is True
    assert res["services"]["redis"] == "connected"


def test_google_login_returns_503_on_database_outage(monkeypatch):
    from fastapi import HTTPException
    from app.api.routes import auth

    monkeypatch.setattr(
        auth.id_token,
        "verify_oauth2_token",
        lambda *_args, **_kwargs: {"email": "user@example.com", "name": "Test", "email_verified": True},
    )

    class FailingDB:
        def query(self, *_args):
            raise OperationalError("SELECT 1", {}, Exception("quota exceeded"))

        def rollback(self):
            pass

    with pytest.raises(HTTPException) as exc:
        auth.google_login(auth.GoogleLoginRequest(token="valid-mock"), db=FailingDB())
    assert exc.value.status_code == 503
    assert "quota" in exc.value.detail.lower()
