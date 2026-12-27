import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel, ValidationError

from broker.app import create_base_app
from broker.settings import Settings, get_settings


def test_health() -> None:
    with TestClient(create_base_app()) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "broker"}


def test_internal_notes_stay_out_of_openapi() -> None:
    operation = create_base_app().openapi()["paths"]["/health"]["get"]

    assert operation["description"].startswith("Report that the broker")
    assert "Liveness only" not in operation["description"]


@pytest.mark.parametrize("path", ["/docs", "/redoc"])
def test_no_page_loads_scripts_from_another_site(path: str) -> None:
    with TestClient(create_base_app()) as client:
        assert client.get(path).status_code == 404


def test_validation_error_does_not_echo_input() -> None:
    class Body(BaseModel):
        count: int

    app = create_base_app()

    @app.post("/probe")
    def probe(body: Body) -> None: ...  # pyright: ignore[reportUnusedFunction]

    with TestClient(app) as client:
        response = client.post("/probe", json={"count": "fake-document-text"})

    assert response.status_code == 422
    assert response.json() == {"detail": "Request validation failed."}


def test_bad_settings_stop_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BROKER_PORT", "fake-secret")

    with pytest.raises(ValidationError) as error, TestClient(create_base_app()):
        pass

    assert "fake-secret" not in str(error.value)


def test_settings_can_be_overridden() -> None:
    loaded: list[Settings] = []

    def load_test_settings() -> Settings:
        loaded.append(Settings(port=1234))
        return loaded[-1]

    app = create_base_app()
    app.dependency_overrides[get_settings] = load_test_settings

    with TestClient(app):
        pass

    assert [settings.port for settings in loaded] == [1234]
