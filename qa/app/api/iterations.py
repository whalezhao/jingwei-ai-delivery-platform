"""测试迭代 —— 按 vega 系统归属。"""

import uuid

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import select

from ..deps import CurrentPerson, DbSession, require_system_access, writable_system_ids
from ..models import Iteration
from ..schemas import IterationCreate, IterationOut, IterationUpdate

router = APIRouter(tags=["iterations"])


async def _require_iteration(
    db, iteration_id: uuid.UUID, person: CurrentPerson, minimum: str = "view"
) -> Iteration:
    iteration = await db.get(Iteration, iteration_id)
    if iteration is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "迭代不存在")
    await require_system_access(db, iteration.system_id, person, minimum)
    return iteration


@router.get("/api/systems/{system_id}/iterations", response_model=list[IterationOut])
async def list_iterations(
    system_id: int, person: CurrentPerson, db: DbSession
) -> list[Iteration]:
    await require_system_access(db, system_id, person)
    stmt = (
        select(Iteration)
        .where(Iteration.system_id == system_id)
        .order_by(Iteration.start_date.desc().nullslast(), Iteration.name)
    )
    return list((await db.execute(stmt)).scalars())


@router.post(
    "/api/systems/{system_id}/iterations",
    response_model=IterationOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_iteration(
    system_id: int, body: IterationCreate, person: CurrentPerson, db: DbSession
) -> Iteration:
    await require_system_access(db, system_id, person, "edit")
    exists = (
        await db.execute(
            select(Iteration.id).where(
                Iteration.system_id == system_id, Iteration.name == body.name
            )
        )
    ).first()
    if exists is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "该迭代名已存在")
    iteration = Iteration(system_id=system_id, **body.model_dump())
    db.add(iteration)
    await db.commit()
    await db.refresh(iteration)
    return iteration


@router.patch("/api/iterations/{iteration_id}", response_model=IterationOut)
async def update_iteration(
    iteration_id: uuid.UUID, body: IterationUpdate, person: CurrentPerson, db: DbSession
) -> Iteration:
    iteration = await _require_iteration(db, iteration_id, person, "edit")
    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(iteration, field, value)
    await db.commit()
    await db.refresh(iteration)
    return iteration


@router.delete("/api/iterations/{iteration_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_iteration(
    iteration_id: uuid.UUID, person: CurrentPerson, db: DbSession
) -> None:
    iteration = await _require_iteration(db, iteration_id, person, "edit")
    await db.delete(iteration)
    await db.commit()


@router.get("/api/iterations", response_model=list[IterationOut])
async def list_my_iterations(person: CurrentPerson, db: DbSession) -> list[Iteration]:
    """跨系统列出当前用户可见的全部迭代 —— 统计页和标签选择器需要。"""
    ids = await writable_system_ids(db, person)
    stmt = select(Iteration).order_by(Iteration.start_date.desc().nullslast())
    if ids is not None:
        if not ids:
            return []
        stmt = stmt.where(Iteration.system_id.in_(ids))
    return list((await db.execute(stmt)).scalars())