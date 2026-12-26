---
paths:
  - "**/*.py"
---

# Comments and docstrings

Ruff enforces what it can (Google convention, see `pyproject.toml`). The rest is on review.

## Route and model docstrings are public

FastAPI publishes them in OpenAPI. Write for someone calling the API, using `summary=`, the
docstring and `Field(description=...)`. Everything after a form feed (`\f`) is left out, so put
internal notes there. Use a normal string, not `r"""`, or the `\f` does nothing.

```python
# good
@router.get("", status_code=status.HTTP_200_OK, summary="Check that the vault is up")
async def get_health() -> HealthResponse:
    """Report that the vault process is running.

    \f
    Liveness only, so a slow dependency never restarts the process.
    """


# bad: publishes an internal note, and says nothing to a caller
async def get_health() -> HealthResponse:
    """Handler for health. TODO: maybe check the DB, Sam said it was flaky."""
```

## Other functions

Add a docstring only when it says something the name and signature do not.

```python
def close_session(session_id: str) -> None:
    """Safe to call twice; the second call does nothing."""  # good


def close_session(session_id: str) -> None:
    """Close the session with the given session ID."""  # bad: delete it
```

## Comments say why

```python
# good
# Rescan at approval: the employee may have edited the text after the first scan.
# bad
# Loop over the matches.
```

No commented-out code. A TODO names an owner or an issue: `# TODO(#12): ...`.
