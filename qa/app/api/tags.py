"""测试标签 —— 按 vega 系统归属，可挂到一个迭代上。"""

import uuid

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import delete, select

from ..deps import CurrentPerson, DbSession, require_system_access, writable_system_ids
from ..models import Iteration, Tag, TaskTag
from ..schemas import TagCreate, TagIdList, TagOut, TagUpdate

router = APIRouter(tags=["tags"])


async def _require_tag(db, tag_id: uuid.UUID, person: CurrentPerson, minimum: str = "view") -> Tag:
    tag = await db.get(Tag, tag_id)
    if tag is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "标签不存在")
    await require_system_access(db, tag.system_id, person, minimum)
    return tag


async def _check_iteration_belongs(
    db, iteration_id: uuid.UUID | None, system_id: int
) -> None:
    if iteration_id is None:
        return
    iteration = await db.get(Iteration, iteration_id)
    if iteration is None or iteration.system_id != system_id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "迭代不存在或不属于该系统")


@router.get("/api/systems/{system_id}/tags", response_model=list[TagOut])
async def list_tags(
    system_id: int, person: CurrentPerson, db: DbSession
) -> list[Tag]:
    await require_system_access(db, system_id, person)
    stmt = select(Tag).where(Tag.system_id == system_id).order_by(Tag.name)
    return list((await db.execute(stmt)).scalars())


@router.get("/api/tags", response_model=list[TagOut])
async def list_my_tags(person: CurrentPerson, db: DbSession) -> list[Tag]:
    """跨系统列出当前用户可见的全部标签 —— 任务筛选与用例选择器需要。"""
    ids = await writable_system_ids(db, person)
    stmt = select(Tag).order_by(Tag.name)
    if ids is not None:
        if not ids:
            return []
        stmt = stmt.where(Tag.system_id.in_(ids))
    return list((await db.execute(stmt)).scalars())


@router.post(
    "/api/systems/{system_id}/tags",
    response_model=TagOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_tag(
    system_id: int, body: TagCreate, person: CurrentPerson, db: DbSession
) -> Tag:
    await require_system_access(db, system_id, person, "edit")
    await _check_iteration_belongs(db, body.iteration_id, system_id)
    exists = (
        await db.execute(
            select(Tag.id).where(Tag.system_id == system_id, Tag.name == body.name)
        )
    ).first()
    if exists is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "该标签名已存在")
    tag = Tag(system_id=system_id, **body.model_dump())
    db.add(tag)
    await db.commit()
    await db.refresh(tag)
    return tag


@router.patch("/api/tags/{tag_id}", response_model=TagOut)
async def update_tag(
    tag_id: uuid.UUID, body: TagUpdate, person: CurrentPerson, db: DbSession
) -> Tag:
    tag = await _require_tag(db, tag_id, person, "edit")
    data = body.model_dump(exclude_unset=True)
    if "iteration_id" in data:
        await _check_iteration_belongs(db, data["iteration_id"], tag.system_id)
    for field, value in data.items():
        setattr(tag, field, value)
    await db.commit()
    await db.refresh(tag)
    return tag


@router.delete("/api/tags/{tag_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_tag(tag_id: uuid.UUID, person: CurrentPerson, db: DbSession) -> None:
    tag = await _require_tag(db, tag_id, person, "edit")
    await db.delete(tag)
    await db.commit()


# ------------------------------------------------------------------ 任务标签绑定


async def _task_system(db, task_id: uuid.UUID, person: CurrentPerson, minimum: str) -> int:
    from .task_common import require_task

    task = await require_task(db, task_id, person, minimum)
    return task.system_id


@router.get("/api/tasks/{task_id}/tags", response_model=list[TagOut])
async def list_task_tags(
    task_id: uuid.UUID, person: CurrentPerson, db: DbSession
) -> list[Tag]:
    await _task_system(db, task_id, person, "view")
    stmt = (
        select(Tag)
        .join(TaskTag, TaskTag.tag_id == Tag.id)
        .where(TaskTag.task_id == task_id)
        .order_by(Tag.name)
    )
    return list((await db.execute(stmt)).scalars())


@router.put("/api/tasks/{task_id}/tags", response_model=list[TagOut])
async def set_task_tags(
    task_id: uuid.UUID, body: TagIdList, person: CurrentPerson, db: DbSession
) -> list[Tag]:
    system_id = await _task_system(db, task_id, person, "edit")
    wanted = set(body.tag_ids)
    tags: list[Tag] = []
    if wanted:
        tags = list((await db.execute(select(Tag).where(Tag.id.in_(wanted)))).scalars())
        if len(tags) != len(wanted):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "有标签不存在")
        if any(tag.system_id != system_id for tag in tags):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "标签不属于该任务所在系统")
    await db.execute(delete(TaskTag).where(TaskTag.task_id == task_id))
    for tag in tags:
        db.add(TaskTag(task_id=task_id, tag_id=tag.id))
    await db.commit()
    return sorted(tags, key=lambda tag: tag.name)
