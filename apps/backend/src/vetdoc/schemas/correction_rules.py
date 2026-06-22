"""Pydantic v2 DTOs for the correction-rules CRUD API."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from vetdoc.domain.correction_rule import RuleAction, RuleCondition


class CorrectionRuleRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    source_document_id: UUID | None
    source_page_no: int | None
    source_element_index: int | None
    condition: dict
    action: dict
    description: str
    is_active: bool
    times_applied: int
    created_at: datetime
    updated_at: datetime


class CorrectionRuleCreate(BaseModel):
    """POST /correction-rules body."""

    condition: RuleCondition
    action: RuleAction
    description: str = Field(..., min_length=3, max_length=500)
    is_active: bool = True


class CorrectionRuleUpdate(BaseModel):
    """PATCH /correction-rules/{id} body. All fields optional."""

    condition: RuleCondition | None = None
    action: RuleAction | None = None
    description: str | None = Field(default=None, min_length=3, max_length=500)
    is_active: bool | None = None


class CorrectionRulesList(BaseModel):
    rules: list[CorrectionRuleRead]
    total: int
    active: int
