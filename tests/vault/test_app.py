import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel, ValidationError
from tests.vault.session.standins import BROKER, TOKEN

from vault.app import create_app
from vault.settings import Settings, get_settings


@pytest.fixture(autouse=True)
def _token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VAULT_BROKER_TOKEN", TOKEN)


def test_health() -> None:
    with TestClient(create_app()) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "vault"}


def test_internal_notes_stay_out_of_openapi() -> None:
    operation = create_app().openapi()["paths"]["/health"]["get"]

    assert operation["description"].startswith("Report that the vault")
    assert "Liveness only" not in operation["description"]


@pytest.mark.parametrize("path", ["/docs", "/redoc"])
def test_docs_pages_are_off(path: str) -> None:
    with TestClient(create_app()) as client:
        assert client.get(path).status_code == 404


def test_validation_error_does_not_echo_input() -> None:
    class Body(BaseModel):
        count: int

    app = create_app()

    @app.post("/probe")
    def probe(body: Body) -> None: ...  # pyright: ignore[reportUnusedFunction]

    with TestClient(app) as client:
        response = client.post("/probe", json={"count": "fake-document-text"})

    assert response.status_code == 422
    assert response.json() == {"detail": "Request validation failed."}


def test_bad_settings_stop_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VAULT_PORT", "fake-secret")

    with pytest.raises(ValidationError) as error, TestClient(create_app()):
        pass

    assert "fake-secret" not in str(error.value)


def test_settings_can_be_overridden() -> None:
    loaded: list[Settings] = []

    def load_test_settings() -> Settings:
        loaded.append(Settings(port=1234))
        return loaded[-1]

    app = create_app()
    app.dependency_overrides[get_settings] = load_test_settings

    with TestClient(app):
        pass

    assert [settings.port for settings in loaded] == [1234]


def test_a_vault_without_a_token_does_not_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VAULT_BROKER_TOKEN")

    with pytest.raises(ValidationError):
        create_app()


def test_only_the_health_check_is_open() -> None:
    with TestClient(create_app(), base_url="https://vault.example") as client:
        assert client.get("/release").status_code == 401
        assert client.get("/release", headers=BROKER).json()["status"] == "preparing"
        assert client.get("/review").status_code == 403


@pytest.mark.parametrize("path", ["/health", "/static/pages.js", "/static/missing.js"])
def test_the_page_policy_covers_everything(path: str) -> None:
    with TestClient(create_app(), base_url="https://vault.example") as client:
        headers = client.get(path).headers

    assert headers["Cache-Control"] == "no-store"
    assert "default-src 'none'" in headers["Content-Security-Policy"]
