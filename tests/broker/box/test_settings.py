import pytest
from pydantic import ValidationError

from broker.box import BoxSettings


def test_reads_its_own_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BROKER_BOX_API_URL", "http://sprite.internal/v1/gateway/box/conn_1/2.0/")
    monkeypatch.setenv("BROKER_BOX_FOLDER_ID", "123")

    settings = BoxSettings()  # pyright: ignore[reportCallIssue]

    assert settings.api_url == "http://sprite.internal/v1/gateway/box/conn_1/2.0"
    assert settings.folder_id == "123"


@pytest.mark.parametrize(
    "api_url",
    [
        "http://api.box.com/2.0",
        "sprite.internal/v1/gateway",
        "https://user:fake-secret@example.com",
        "https://example.com/?token=fake-secret",
        "https://example.com:fake-secret",
    ],
)
def test_refuses_an_unsafe_url_without_repeating_it(api_url: str) -> None:
    with pytest.raises(ValidationError) as error:
        BoxSettings(api_url=api_url, folder_id="123")

    assert "fake-secret" not in str(error.value)


@pytest.mark.parametrize("folder_id", ["", "abc", "1/../2", "12 "])
def test_refuses_a_folder_id_that_is_not_digits(folder_id: str) -> None:
    with pytest.raises(ValidationError):
        BoxSettings(api_url="https://example.com", folder_id=folder_id)
