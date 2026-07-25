"""Step 3 acceptance tests for the two-tier config system, against an
isolated in-memory DB (never touches the dev aegis.db file)."""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, create_engine

from app.db import get_session, init_db
from app.main import app

test_engine = create_engine(
    "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
)
init_db(test_engine)


def _override_get_session():
    with Session(test_engine) as session:
        yield session


client = TestClient(app)  # no lifespan -> startup never touches real aegis.db


@pytest.fixture(autouse=True)
def _use_this_files_db():
    # Function-scoped, not a module-level app.dependency_overrides mutation:
    # several test files share the same `app` singleton and each points
    # dependency_overrides[get_session] at its OWN in-memory test_engine.
    # A one-time module-level assignment gets clobbered by whichever test
    # file's module happens to import last during collection, silently
    # pointing this file's client at a different file's database. Resetting
    # it immediately before (and clearing after) every test in this file
    # makes it immune to import order.
    app.dependency_overrides[get_session] = _override_get_session
    yield
    app.dependency_overrides.pop(get_session, None)


def test_get_policy_weights_defaults():
    r = client.get("/api/policy-weights")
    assert r.status_code == 200
    body = r.json()
    assert body == {"energy": 30, "comfort": 30, "carbon": 25, "cost": 15, "mode": "Balanced"}


def test_put_policy_weights_mode_preset():
    r = client.put("/api/policy-weights", json={"mode": "Eco-First"})
    assert r.status_code == 200
    body = r.json()
    assert body["mode"] == "Eco-First"
    assert body == {"energy": 20, "comfort": 20, "carbon": 50, "cost": 10, "mode": "Eco-First"}
    # restore
    client.put("/api/policy-weights", json={"mode": "Balanced"})


def test_put_policy_weights_slider_renormalizes_to_100():
    r = client.put("/api/policy-weights", json={"energy": 80})
    assert r.status_code == 200
    body = r.json()
    assert body["energy"] + body["comfort"] + body["carbon"] + body["cost"] == 100
    assert body["energy"] > body["comfort"]  # energy nudged up relative to others
    client.put("/api/policy-weights", json={"mode": "Balanced"})


def test_get_safety_limits_returns_all_six_zone_types():
    r = client.get("/api/safety-limits")
    assert r.status_code == 200
    body = r.json()
    assert len(body) == 6
    zone_types = {row["zoneType"] for row in body}
    assert zone_types == {
        "Perimeter Office", "Conference Room", "Open Floor / Core",
        "Reception / Lobby", "Server / Equipment Room", "Storage / Back Office",
    }


def test_put_safety_limits_without_role_is_rejected():
    r = client.put("/api/safety-limits/perimeter-office", json={"tempMaxC": 30})
    assert r.status_code == 422  # role is a required field, missing entirely


def test_put_safety_limits_wrong_role_is_403():
    r = client.put(
        "/api/safety-limits/perimeter-office",
        json={"role": "operator", "tempMaxC": 30},
    )
    assert r.status_code == 403


def test_put_safety_limits_facility_engineer_succeeds():
    r = client.put(
        "/api/safety-limits/perimeter-office",
        json={"role": "facility_engineer", "tempMaxC": 28.5},
    )
    assert r.status_code == 200
    assert r.json()["tempMaxC"] == 28.5

    # confirm it persisted
    r2 = client.get("/api/safety-limits")
    row = next(x for x in r2.json() if x["zoneType"] == "Perimeter Office")
    assert row["tempMaxC"] == 28.5
    assert row["zoneTypeSlug"] == "perimeter-office"


def test_put_safety_limits_unknown_zone_type_404():
    r = client.put(
        "/api/safety-limits/not-a-zone",
        json={"role": "facility_engineer", "tempMaxC": 30},
    )
    assert r.status_code == 404
