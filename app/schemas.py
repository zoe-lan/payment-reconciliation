"""Shapes of the JSON bodies the browser posts, checked at the edge with pydantic.

These models only check types and sizes, so a malformed request gets a clear 400 before any service code
runs. The business rules (allowed final statuses, who may act, balances, known rows) stay in the services.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal, TypeVar

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StrictInt, ValidationError

from app.services.errors import ValidationFailed

MAX_TEXT = 2000


def _as_text(value: Any) -> Any:
    """Row keys arrive as text ("12", "new-3"); accept a plain number too."""
    return str(value) if isinstance(value, int) and not isinstance(value, bool) else value


Text = Annotated[str, Field(max_length=MAX_TEXT)]
Name = Annotated[str, Field(min_length=1, max_length=64)]
RowKey = Annotated[str, BeforeValidator(_as_text), Field(min_length=1, max_length=32)]
CellValue = Text | int | float | None


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---------------------------------------------------------------- final status of one trade (US-13)


class FinalDecisionIn(Payload):
    status: Annotated[str, Field(max_length=40)] = ""
    bank_ref: Annotated[str, Field(max_length=200)] | None = None
    reason: Text | None = None
    version: int | None = None


class RemoveFinalIn(Payload):
    reason: Text | None = None


# ---------------------------------------------------------------- Dealer Mapping draft (US-30)


class MappingCellIn(Payload):
    sheet: Name
    row: RowKey
    column: Annotated[str, Field(min_length=1, max_length=200)]
    value: CellValue = None


class MappingSheetIn(Payload):
    sheet: Name


class MappingRowIn(Payload):
    sheet: Name
    row: RowKey


# ---------------------------------------------------------------- final Outstanding Report (US-33)


class OutstandingRowIn(Payload):
    src: StrictInt | None = None
    values: dict[Annotated[str, Field(max_length=40)], CellValue] | None = None


class OutstandingEditIn(Payload):
    base_version_id: StrictInt
    currencies: dict[
        Annotated[str, Field(max_length=8)],
        dict[Literal["cnr", "dnr"], Annotated[list[OutstandingRowIn], Field(max_length=2000)]],
    ]


# ---------------------------------------------------------------- parsing

M = TypeVar("M", bound=BaseModel)


def parse(model: type[M], data: Any) -> M:
    """The request body as `model`, or ValidationFailed (HTTP 400) naming the first fields that are wrong."""
    try:
        return model.model_validate({} if data is None else data)
    except ValidationError as err:
        raise ValidationFailed(f"Invalid request: {_describe(err)}.") from None


def _describe(err: ValidationError) -> str:
    parts = []
    for item in err.errors(include_url=False)[:3]:
        where = ".".join(str(p) for p in item["loc"]) or "body"
        parts.append(f"{where}: {item['msg']}")
    return "; ".join(parts)
