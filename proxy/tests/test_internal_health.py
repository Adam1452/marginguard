from fastapi.testclient import TestClient

from marginguard.main import app


def test_health_reports_ok_and_db_connectivity():
    with TestClient(app) as client:
        response = client.get("/internal/health")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["db_connected"] is True
    assert body["queued_telemetry_count"] == 0
    assert "version" in body
