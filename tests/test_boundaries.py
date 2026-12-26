"""The broker and the vault deploy separately and share only `contracts`."""

import ast
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN = {
    "broker": {"vault"},
    "vault": {"broker"},
    # Otherwise contracts would be a back door between the two.
    "contracts": {"broker", "vault"},
}


def imported_packages(source: str) -> set[str]:
    names: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.append(node.module)
        elif (
            isinstance(node, ast.Call)
            and ast.unparse(node.func).endswith(("import_module", "__import__"))
            and node.args
            and isinstance(first := node.args[0], ast.Constant)
        ):
            names.append(str(first.value))
    return {name.split(".")[0] for name in names}


@pytest.mark.parametrize("package", FORBIDDEN)
def test_source_does_not_import_across_the_boundary(package: str) -> None:
    files = sorted((ROOT / package / "src").rglob("*.py"))
    assert files, f"no source found for {package}"

    offenders = [
        str(file.relative_to(ROOT))
        for file in files
        if imported_packages(file.read_text()) & FORBIDDEN[package]
    ]

    assert not offenders, f"{package} must not import {FORBIDDEN[package]}: {offenders}"


@pytest.mark.parametrize("package", FORBIDDEN)
def test_package_does_not_depend_across_the_boundary(package: str) -> None:
    project = tomllib.loads((ROOT / package / "pyproject.toml").read_text())["project"]
    names = {d.split(">")[0].split("=")[0].split("[")[0].strip() for d in project["dependencies"]}

    assert not names & FORBIDDEN[package]


@pytest.mark.parametrize(
    "source",
    [
        "import vault",
        "import vault.app as app",
        "from vault.app import create_app",
        'importlib.import_module("vault.app")',
        '__import__("vault")',
    ],
)
def test_detects_every_import_form(source: str) -> None:
    assert imported_packages(source) == {"vault"}
