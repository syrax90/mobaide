"""Wire models of the custom agent types that the agent keeps.

The row shape and the field rules are those of the relay's account list, so a
client reads both with one model.
"""
from __future__ import annotations

from pydantic import BaseModel, Field, field_validator, model_validator

MAX_TYPE_NAME = 60
MAX_TYPE_COMMAND = 1000
MAX_TYPES = 20

CUSTOM_AGENT_TYPES_EVENT = "custom_agent_types.changed"
CUSTOM_AGENT_TYPES_CAPABILITIES: dict[str, object] = {"local": True}

SKIP_EXISTS = "exists"
SKIP_NAME_TAKEN = "name_taken"
SKIP_LIMIT = "limit"
SKIP_INVALID = "invalid"


def clean_field(value: str) -> str:
    """The stored form of a name or a command: trimmed, never blank.

    A NUL would make the command impossible to launch: argv refuses it.
    """
    if "\x00" in value:
        raise ValueError("must not contain NUL characters")
    stripped = value.strip()
    if not stripped:
        raise ValueError("must not be blank")
    return stripped


class CustomAgentType(BaseModel):
    id: str
    name: str
    command: str
    created_at: str
    updated_at: str


class CustomAgentTypesResponse(BaseModel):
    types: list[CustomAgentType]
    import_done: bool


class CreateCustomAgentTypeRequest(BaseModel):
    name: str = Field(min_length=1, max_length=MAX_TYPE_NAME)
    command: str = Field(min_length=1, max_length=MAX_TYPE_COMMAND)

    @field_validator("name", "command")
    @classmethod
    def _clean(cls, value: str) -> str:
        return clean_field(value)


class UpdateCustomAgentTypeRequest(BaseModel):
    """Omitted or null fields stay as they are; a blank field is an error."""

    name: str | None = Field(default=None, max_length=MAX_TYPE_NAME)
    command: str | None = Field(default=None, max_length=MAX_TYPE_COMMAND)

    @field_validator("name", "command")
    @classmethod
    def _clean(cls, value: str | None) -> str | None:
        return None if value is None else clean_field(value)

    @model_validator(mode="after")
    def _require_a_field(self) -> "UpdateCustomAgentTypeRequest":
        if self.name is None and self.command is None:
            raise ValueError("at least one of name/command must be provided")
        return self


class ImportCustomAgentTypeItem(BaseModel):
    """One type of the account list. Each item is checked on its own, so a
    bad item is skipped and does not refuse the others."""

    id: object = None
    name: object = None
    command: object = None


class ImportCustomAgentTypesRequest(BaseModel):
    types: list[ImportCustomAgentTypeItem] = Field(max_length=MAX_TYPES)


class ImportSkip(BaseModel):
    id: str
    reason: str


class ImportCustomAgentTypesResponse(CustomAgentTypesResponse):
    imported: list[str]
    skipped: list[ImportSkip]
