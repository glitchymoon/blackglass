from pydantic import BaseModel, ConfigDict


# A comment, not a docstring: Pydantic would publish it as the description of every model.
# Payloads carry document text. Even so, a ValidationError can still name unknown fields and keeps
# its input in `.errors()`, so never log one or send it anywhere.
class WireModel(BaseModel):  # noqa: D101
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
