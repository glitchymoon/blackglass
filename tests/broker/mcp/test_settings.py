import traceback
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from tests.broker.mcp.harness import PUBLIC_URL
from tests.fakes import samples

from broker.mcp import McpSettings
from broker.mcp.service import load_company_terms

TERMS = samples.DEMO / "company_terms.json"


def settings(**changes: Any) -> McpSettings:
    values: dict[str, Any] = {"public_url": PUBLIC_URL, "company_terms_file": TERMS}
    return McpSettings(**values | changes)


def test_reads_its_own_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BROKER_MCP_PUBLIC_URL", "https://broker.test/")
    monkeypatch.setenv("BROKER_MCP_COMPANY_TERMS_FILE", str(TERMS))
    monkeypatch.setenv("BROKER_MCP_ALLOWED_HOSTS", '["broker.test"]')
    monkeypatch.setenv("BROKER_MCP_MAX_SESSIONS_PER_EMPLOYEE", "1")

    loaded = McpSettings()  # pyright: ignore[reportCallIssue]

    assert loaded.public_url == "https://broker.test"
    assert loaded.allowed_hosts == ["broker.test"]
    assert loaded.max_sessions_per_employee == 1
    assert load_company_terms(loaded) == samples.company_terms()


@pytest.mark.parametrize("url", ["https://broker.test", "http://127.0.0.1:8000"])
def test_takes_https_or_loopback(url: str) -> None:
    assert settings(public_url=url).public_url == url


@pytest.mark.parametrize(
    "url",
    [
        "http://broker.test",
        "https://user:fake-secret@broker.test",
        "https://broker.test?fake-secret=1",
        "https://broker.test#fake-secret",
        "broker.test",
        "https://broker.test:fake-secret",
    ],
)
def test_refuses_other_addresses_without_repeating_them(url: str) -> None:
    with pytest.raises(ValidationError) as error:
        settings(public_url=url)

    assert "fake-secret" not in str(error.value)


@pytest.mark.parametrize("changes", [{"max_sessions_per_employee": 0}, {"wait_seconds": 0}])
def test_refuses_useless_limits(changes: dict[str, int]) -> None:
    with pytest.raises(ValidationError):
        settings(**changes)


def test_a_missing_terms_file_stops_startup(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        settings(company_terms_file=tmp_path / "missing.json")


@pytest.mark.parametrize(
    "content",
    [
        '[{"value": "Acme Corp", "kind": "NOPE"}]',
        '[{"value": "Acme Corp", "kind": "COMPANY", "Acme Corp": 1}]',
        "Acme Corp",
    ],
)
def test_a_bad_terms_file_is_not_quoted(tmp_path: Path, content: str) -> None:
    file = tmp_path / "terms.json"
    file.write_text(content)

    with pytest.raises(ValueError, match="company terms file is not valid") as error:
        load_company_terms(settings(company_terms_file=file))

    assert error.value.__context__ is None
    assert "Acme" not in "".join(traceback.format_exception(error.value))
