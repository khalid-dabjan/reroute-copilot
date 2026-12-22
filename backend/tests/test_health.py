from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def test_health_ok_when_database_answers(client: TestClient) -> None:
    response = client.get("/api/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


def test_health_503_when_database_unreachable(settings: Settings) -> None:
    # Port 1 on localhost refuses connections, so the real driver fails fast.
    unreachable = settings.model_copy(
        update={
            "database_url": "postgresql+asyncpg://nobody:wrong@127.0.0.1:1/missing",
            "db_connect_timeout_seconds": 1.0,
        }
    )
    with TestClient(create_app(unreachable)) as client:
        response = client.get("/api/health")

    assert response.status_code == 503
    assert response.json() == {"status": "degraded", "database": "unavailable"}


def test_health_503_body_does_not_leak_connection_details(settings: Settings) -> None:
    unreachable = settings.model_copy(
        update={"database_url": "postgresql+asyncpg://secretuser:secretpw@127.0.0.1:1/x"}
    )
    with TestClient(create_app(unreachable)) as client:
        body = client.get("/api/health").text

    assert "secret" not in body
    assert "127.0.0.1" not in body
