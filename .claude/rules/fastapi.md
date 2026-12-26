---
paths:
  - "broker/**/*.py"
  - "vault/**/*.py"
  - "contracts/**/*.py"
---

# FastAPI rules

FastAPI changes quickly. Check https://fastapi.tiangolo.com against the version in `uv.lock`
before relying on memory.

## Dependencies are `Annotated`

```python
# good
SettingsDep = Annotated[Settings, Depends(get_settings, scope="lifespan")]


async def read(settings: SettingsDep) -> Thing: ...


# bad
async def read(settings: Settings = Depends(get_settings)) -> Thing: ...
```

## Settings and shared resources come from dependencies

Use `scope="lifespan"` for anything created once and shared. Never `@app.on_event`, and no
module-level settings object or client. Tests replace them with `app.dependency_overrides`.

## Every route declares its output and status, on a prefixed router

```python
# good
router = APIRouter(prefix="/sessions", tags=["sessions"])


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_session(body: NewSession) -> Session: ...


# bad
@app.post("/sessions")
async def create_session(body: dict): ...
```

Routes live in `routers/`. Apps are built by `create_app()`.

## `async def` only for code that never blocks

```python
# good: blocking work runs in FastAPI's thread pool
def fetch() -> Report:
    return slow_sync_call()


# bad: stalls every other request
async def fetch() -> Report:
    return slow_sync_call()
```

## Errors never repeat input

Input may be document text or a secret. Each app replaces FastAPI's validation error, which
echoes the input (`errors.py`). Keep it that way.

```python
# good
raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Unsupported file type.")

# bad
raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=f"Cannot read: {text[:80]}")
```

The same goes for exception messages and log lines: unhandled exceptions are logged with their
message and traceback.
