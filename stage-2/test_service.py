"""Integration tests for Exposure Stage 2 service."""
from __future__ import annotations

import httpx

BASE_URL = "http://127.0.0.1:8080"


def test_health():
    resp = httpx.get(f"{BASE_URL}/health", trust_env=False)
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_stage2_ecosystems_and_workflow():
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

    # Release wren version
    headers_feed = {"Authorization": "Bearer token-feed", "Idempotency-Key": "rel-1"}
    resp = client.post("/releases", json={"ecosystem": "wren", "package": "libz", "version": "1.0.0", "day": 0}, headers=headers_feed)
    assert resp.status_code == 201

    resp = client.post("/releases", json={"ecosystem": "wren", "package": "libz", "version": "1.1.0", "day": 0}, headers={"Authorization": "Bearer token-feed", "Idempotency-Key": "rel-2"})
    assert resp.status_code == 201

    # Publish advisory
    A1 = {
        "advisory_id": "A1",
        "ecosystem": "wren",
        "package": "libz",
        "ranges": [{"introduced": None, "fixed": "1.1.0"}],
        "severity": 75,
        "likelihood": 100,
        "day": 0,
    }
    resp = client.post("/advisories", json=A1, headers={"Authorization": "Bearer token-feed", "Idempotency-Key": "adv-1"})
    assert resp.status_code == 201

    # Scan deployment d1 running wren libz 1.0.0
    resp = client.post("/deployments/d1/scans", json={"day": 0, "packages": [{"ecosystem": "wren", "package": "libz", "version": "1.0.0"}]}, headers={"Authorization": "Bearer token-scanner", "Idempotency-Key": "scan-1"})
    assert resp.status_code == 200

    # Ops check exposures
    resp = client.get("/exposures", headers={"Authorization": "Bearer token-ops"})
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["exposures"]) == 1
    assert data["exposures"][0]["ecosystem"] == "wren"
    assert data["exposures"][0]["package"] == "libz"

    # Test Yank
    resp = client.post("/yanks", json={"ecosystem": "wren", "package": "libz", "version": "1.1.0", "day": 0}, headers={"Authorization": "Bearer token-feed", "Idempotency-Key": "yank-1"})
    assert resp.status_code == 200

    # Test Freeze
    resp = client.post("/freezes", json={"deployment_id": "d1", "from": 0, "until": 3, "day": 0}, headers={"Authorization": "Bearer token-ops", "Idempotency-Key": "freeze-1"})
    assert resp.status_code == 201

    # Test Dashboard GET /dashboard
    resp = client.get("/dashboard")
    assert resp.status_code == 200
    html = resp.text
    assert "data-testid=\"dashboard-token\"" in html
    assert "data-testid=\"dashboard-open\"" in html
    assert "data-testid=\"summary-risk\"" in html

    client.close()
    print("STAGE 2 TESTS PASSED SUCCESSFULLY!")


if __name__ == "__main__":
    test_health()
    test_stage2_ecosystems_and_workflow()
