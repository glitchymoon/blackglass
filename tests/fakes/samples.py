from pathlib import Path

from pydantic import TypeAdapter

from contracts import CompanyTerm

DEMO = Path(__file__).resolve().parents[2] / "demo"


def read(name: str) -> str:
    return (DEMO / name).read_text(encoding="utf-8")


def company_terms() -> tuple[CompanyTerm, ...]:
    return TypeAdapter(tuple[CompanyTerm, ...]).validate_json(read("company_terms.json"))
