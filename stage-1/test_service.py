"""Integration tests for Exposure Stage 1 service."""
from __future__ import annotations

import httpx

BASE_URL = "http://127.0.0.1:8080"


def test_health():
    resp = httpx.get(f"{BASE_URL}/health", trust_env=False)
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_reset_and_basic_workflow():
    client = httpx.Client(base_url=BASE_URL, timeout=5.0, trust_env=False)
    
    # Reset fixture
    fixture = {
        "teams": [{"team_id": "t1", "token": "token-t1"}],
        "deployments": [{"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0, 3]}],
        "feed_token": "token-feed",
        "scanner_token": "token-scanner",
        "ops_token": "token-ops",
    }
    resp = client.post("/_test/reset", json=fixture)
    assert resp.status_code == 204

    # Feed releases libz 1.0.0 and 1.2.0
    headers_feed = {"Authorization": "Bearer token-feed", "Idempotency-Key": "rel-1"}
    resp = client.post("/releases", json={"package": "libz", "version": "1.0.0", "day": 0}, headers=headers_feed)
    assert resp.status_code == 201

    headers_feed2 = {"Authorization": "Bearer token-feed", "Idempotency-Key": "rel-2"}
    resp = client.post("/releases", json={"package": "libz", "version": "1.2.0", "day": 0}, headers=headers_feed2)
    assert resp.status_code == 201

    # Publish advisory A1
    A1 = {
        "advisory_id": "A1",
        "package": "libz",
        "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}],
        "severity": 75,
        "likelihood": 100,
        "day": 0,
    }
    headers_adv = {"Authorization": "Bearer token-feed", "Idempotency-Key": "adv-1"}
    resp = client.post("/advisories", json=A1, headers=headers_adv)
    assert resp.status_code == 201

    # Scanner scans d1 running libz 1.0.0 on day 0
    headers_scan = {"Authorization": "Bearer token-scanner", "Idempotency-Key": "scan-1"}
    resp = client.post("/deployments/d1/scans", json={"day": 0, "packages": [{"package": "libz", "version": "1.0.0"}]}, headers=headers_scan)
    assert resp.status_code == 200

    # Ops checks exposures
    headers_ops = {"Authorization": "Bearer token-ops"}
    resp = client.get("/exposures", headers=headers_ops)
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["exposures"]) == 1
    exp = data["exposures"][0]
    assert exp["deployment_id"] == "d1"
    assert exp["advisory_id"] == "A1"
    assert exp["opened_day"] == 0

    # Summary check (before plan)
    resp = client.get("/summary", headers=headers_ops)
    assert resp.status_code == 200
    assert resp.json()["risk"] == 3 * 75

    # Ops requests plan for day 0
    headers_plan = {"Authorization": "Bearer token-ops", "Idempotency-Key": "plan-1"}
    resp = client.post("/plans", json={"day": 0, "slots": 1}, headers=headers_plan)
    assert resp.status_code == 201
    plan = resp.json()["plan"]
    assert len(plan["upgrades"]) == 1
    assert plan["upgrades"][0]["version"] == "1.2.0"

    # Scanner scans d1 running libz 1.2.0 on day 1 (carrying out the upgrade)
    headers_scan2 = {"Authorization": "Bearer token-scanner", "Idempotency-Key": "scan-2"}
    resp = client.post("/deployments/d1/scans", json={"day": 1, "packages": [{"package": "libz", "version": "1.2.0"}]}, headers=headers_scan2)
    assert resp.status_code == 200

    # Exposures should now be empty after scan on day 1
    resp = client.get("/exposures", headers=headers_ops)
    assert resp.status_code == 200
    assert resp.json()["exposures"] == []

    client.close()
    print("ALL TESTS PASSED SUCCESSFULLY!")


if __name__ == "__main__":
    test_health()
    test_reset_and_basic_workflow()
