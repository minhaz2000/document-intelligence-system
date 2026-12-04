"""Health endpoint, error envelope, CORS and optional API-key auth."""

from __future__ import annotations

from fastapi import Depends
from fastapi.testclient import TestClient

from app.config import Settings
from app.deps import require_api_key
from app.main import API_PREFIX, create_app


def test_health_ok(client: TestClient) -> None:
    response = client.get(f"{API_PREFIX}/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["database"] == "ok"
    assert body["queue_backend"] == "db"
    assert body["llm_configured"] is False
    assert isinstance(body["tesseract_available"], bool)


def test_openapi_docs_available(client: TestClient) -> None:
    assert client.get("/docs").status_code == 200
    schema = client.get(f"{API_PREFIX}/openapi.json").json()
    assert f"{API_PREFIX}/health" in schema["paths"]


def test_unknown_route_uses_error_envelope(client: TestClient) -> None:
    response = client.get(f"{API_PREFIX}/does-not-exist")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOUND"


def test_unhandled_exception_returns_json_500(settings: Settings) -> None:
    app = create_app(settings)

    @app.get("/boom")
    def boom() -> None:
        raise RuntimeError("secret internals")

    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/boom")
    assert response.status_code == 500
    assert response.json() == {"error": {"code": "INTERNAL_ERROR", "message": "An unexpected error occurred", "details": None}}


def test_cors_allows_frontend_origin(client: TestClient) -> None:
    response = client.options(
        f"{API_PREFIX}/health",
        headers={"Origin": "http://localhost:3000", "Access-Control-Request-Method": "GET"},
    )
    assert response.headers.get("access-control-allow-origin") == "http://localhost:3000"


def _app_with_protected_route(settings: Settings) -> TestClient:
    app = create_app(settings)

    @app.get("/protected", dependencies=[Depends(require_api_key)])
    def protected() -> dict[str, bool]:
        return {"ok": True}

    return TestClient(app)


def test_api_key_not_required_when_unset(settings: Settings) -> None:
    with _app_with_protected_route(settings) as client:
        assert client.get("/protected").status_code == 200


def test_api_key_enforced_when_set(settings: Settings) -> None:
    keyed = settings.model_copy(update={"api_key": "s3cret"})
    with _app_with_protected_route(keyed) as client:
        missing = client.get("/protected")
        assert missing.status_code == 401
        assert missing.json()["error"]["code"] == "UNAUTHORIZED"
        assert client.get("/protected", headers={"X-API-Key": "wrong"}).status_code == 401
        assert client.get("/protected", headers={"X-API-Key": "s3cret"}).status_code == 200
        # health stays public so load balancers can probe it
        assert client.get(f"{API_PREFIX}/health").status_code == 200
