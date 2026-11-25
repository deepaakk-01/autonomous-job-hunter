from fastapi.testclient import TestClient

from app.main import app


def test_application_starts() -> None:
    with TestClient(app):
        assert app.title == "Autonomous Job Hunter AI API"


def test_health_endpoint_returns_http_200() -> None:
    client = TestClient(app)

    response = client.get("/api/v1/health")

    assert response.status_code == 200


def test_health_endpoint_returns_expected_response() -> None:
    client = TestClient(app)

    response = client.get("/api/v1/health")

    assert response.json() == {"status": "ok"}
