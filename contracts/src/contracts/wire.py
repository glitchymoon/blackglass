from pydantic import BaseModel, ConfigDict


# A comment, not a docstring: Pydantic would publish it as the description of every model.
# Payloads carry document text, so a validation error must never quote its input.
class WireModel(BaseModel):  # noqa: D101
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
