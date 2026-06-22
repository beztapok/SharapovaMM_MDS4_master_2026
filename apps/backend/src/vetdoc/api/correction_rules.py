"""CRUD for correction rules.

Rules are reusable matchers that the engine applies during parse_pdf
(infrastructure/parsers/correction_engine.py). When a reviewer creates a
manual override and ticks "save as rule", we INSERT into this table from
override_element.py — but rules can also be authored directly via this API.
"""

from __future__ import annotations

import logging
from uuid import UUID

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import func, select

from vetdoc.api.deps import SessionDep
from vetdoc.domain.correction_rule import RuleAction, RuleCondition
from vetdoc.infrastructure.db.models import CorrectionRuleORM
from vetdoc.schemas.correction_rules import (
    CorrectionRuleCreate,
    CorrectionRuleRead,
    CorrectionRulesList,
    CorrectionRuleUpdate,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/correction-rules", tags=["correction-rules"])


@router.get("", response_model=CorrectionRulesList)
async def list_rules(session: SessionDep) -> CorrectionRulesList:
    rows = (
        await session.scalars(
            select(CorrectionRuleORM).order_by(CorrectionRuleORM.created_at.desc())
        )
    ).all()
    active_count = sum(1 for r in rows if r.is_active)
    return CorrectionRulesList(
        rules=[CorrectionRuleRead.model_validate(r) for r in rows],
        total=len(rows),
        active=active_count,
    )


@router.post("", response_model=CorrectionRuleRead, status_code=status.HTTP_201_CREATED)
async def create_rule(
    payload: CorrectionRuleCreate, session: SessionDep,
) -> CorrectionRuleRead:
    if payload.condition.is_empty():
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="condition cannot be empty (would match every element)",
        )
    if payload.action.is_empty():
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="action cannot be empty",
        )
    row = CorrectionRuleORM(
        condition=payload.condition.model_dump(exclude_none=True),
        action=payload.action.model_dump(exclude_none=True),
        description=payload.description,
        is_active=payload.is_active,
    )
    session.add(row)
    await session.flush()
    await session.refresh(row)
    logger.info("created correction rule %s: %s", row.id, payload.description)
    return CorrectionRuleRead.model_validate(row)


@router.get("/{rule_id}", response_model=CorrectionRuleRead)
async def get_rule(rule_id: UUID, session: SessionDep) -> CorrectionRuleRead:
    row = await session.get(CorrectionRuleORM, rule_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="rule not found")
    return CorrectionRuleRead.model_validate(row)


@router.patch("/{rule_id}", response_model=CorrectionRuleRead)
async def update_rule(
    rule_id: UUID, payload: CorrectionRuleUpdate, session: SessionDep,
) -> CorrectionRuleRead:
    row = await session.get(CorrectionRuleORM, rule_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="rule not found")
    if payload.condition is not None:
        if payload.condition.is_empty():
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY, detail="condition cannot be empty",
            )
        row.condition = payload.condition.model_dump(exclude_none=True)
    if payload.action is not None:
        if payload.action.is_empty():
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY, detail="action cannot be empty",
            )
        row.action = payload.action.model_dump(exclude_none=True)
    if payload.description is not None:
        row.description = payload.description
    if payload.is_active is not None:
        row.is_active = payload.is_active
    await session.flush()
    await session.refresh(row)
    return CorrectionRuleRead.model_validate(row)


@router.delete("/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_rule(rule_id: UUID, session: SessionDep) -> None:
    row = await session.get(CorrectionRuleORM, rule_id)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="rule not found")
    await session.delete(row)
    await session.flush()
