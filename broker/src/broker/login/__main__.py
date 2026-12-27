"""Makes the setting that lists the employees.

Run `python -m broker.login employee-1 employee-2` with every employee at once, and put the last
line it prints into `.env`. Each MCP token is shown this one time only; the setting holds hashes.
"""

import argparse
import json
import re
import secrets
import sys
import warnings
from collections.abc import Sequence
from getpass import GetPassWarning, getpass
from typing import Final

from broker.login.employees import EMPLOYEE_ID_PATTERN, Employee, is_visitor
from broker.login.hashing import MAX_PASSWORD_LENGTH, hash_password, hash_token

_MIN_PASSWORD_LENGTH: Final = 12
_MIN_DIFFERENT_CHARACTERS: Final = 6


def _employee_id(value: str) -> str:
    if not re.fullmatch(EMPLOYEE_ID_PATTERN, value):
        raise argparse.ArgumentTypeError("use up to 64 letters, digits, dots, dashes, underscores")
    if is_visitor(value):
        raise argparse.ArgumentTypeError("IDs that start with visitor- are kept for the demo")
    return value


def _ask_password(employee_id: str) -> str:
    with warnings.catch_warnings():
        # Without a terminal, getpass would warn and then show the password while it is typed.
        warnings.simplefilter("error", GetPassWarning)
        try:
            password = getpass(f"Password for {employee_id}: ")
            repeated = getpass("The same password again: ")
        except GetPassWarning:
            sys.exit("Run this in a terminal, so that the password can stay hidden.")
    if password != repeated:
        sys.exit("The two passwords are different.")
    if not _MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH:
        sys.exit(f"Use {_MIN_PASSWORD_LENGTH} to {MAX_PASSWORD_LENGTH} characters.")
    if len(set(password)) < _MIN_DIFFERENT_CHARACTERS:
        sys.exit(f"Use at least {_MIN_DIFFERENT_CHARACTERS} different characters.")
    return password


def main(arguments: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m broker.login", description=__doc__)
    parser.add_argument("employee_id", nargs="+", type=_employee_id)
    employee_ids: list[str] = parser.parse_args(arguments).employee_id
    if len(set(employee_ids)) != len(employee_ids):
        parser.error("each employee needs their own ID")

    employees: list[Employee] = []
    for employee_id in employee_ids:
        password_hash = hash_password(_ask_password(employee_id))
        token = secrets.token_urlsafe(32)
        employees.append(
            Employee(id=employee_id, password_hash=password_hash, mcp_token_hash=hash_token(token))
        )
        sys.stdout.write(f"MCP token for {employee_id}, to hand over privately: {token}\n")
    setting = json.dumps([employee.model_dump() for employee in employees])
    sys.stdout.write(f"\nBROKER_LOGIN_EMPLOYEES='{setting}'\n")


if __name__ == "__main__":
    main()
