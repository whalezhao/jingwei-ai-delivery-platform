"""把流程模板（CaseFlow）的图合并进任务快照，以及任务侧的依赖编辑。

为什么单独一个模块：aster 把这些函数放在 `api/task_common.py` 里，而 task_common
是 Vega 的核心文件（执行链路也在里面）。同步新功能时按文件边界把它拆出来，
任务侧只做「读快照 + 校验」，不碰执行。
"""

import uuid

from fastapi import HTTPException, status
from sqlalchemy import delete, select, update

from .models import (
    CaseFlow,
    CaseFlowEdge,
    CaseFlowNode,
    Feature,
    TaskCase,
    TaskCaseDependency,
    TaskFeature,
    TestCase,
    TestTask,
)
from .orchestration import validate_graph


async def task_case_meta(db, task_id: uuid.UUID):
    """任务用例的 id/位置/编排标记/用例名/启用状态/所属系统。"""
    return (
        await db.execute(
            select(
                TaskCase.case_id,
                TaskCase.position,
                TaskCase.is_flow_node,
                TestCase.name,
                TestCase.is_active,
                Feature.system_id,
                TaskCase.condition,
                TaskCase.repeat_count,
            )
            .join(TestCase, TestCase.id == TaskCase.case_id)
            .join(Feature, Feature.id == TestCase.feature_id)
            .where(TaskCase.task_id == task_id)
        )
    ).all()


async def validate_task_edges(
    db, task_id: uuid.UUID, edges: list[tuple[uuid.UUID, uuid.UUID]]
) -> list[str]:
    rows = await task_case_meta(db, task_id)
    ids = {row[0] for row in rows}
    names = {row[0]: row[3] for row in rows}
    active = {row[0]: row[4] for row in rows}
    systems = {row[0]: row[5] for row in rows}

    errors = validate_graph(ids, edges, names)
    for case_id, depends_on in edges:
        if case_id in active and not active[case_id]:
            errors.append(f"用例「{names[case_id]}」已停用")
        if depends_on in active and not active[depends_on]:
            errors.append(f"用例「{names[depends_on]}」已停用")
        if (
            case_id in systems
            and depends_on in systems
            and systems[case_id] != systems[depends_on]
        ):
            errors.append("依赖的两端必须属于同一个系统")
    return errors


async def load_flow_graph(db, flow_id: uuid.UUID):
    nodes = (
        await db.execute(
            select(CaseFlowNode, TestCase, Feature)
            .join(TestCase, TestCase.id == CaseFlowNode.case_id)
            .join(Feature, Feature.id == TestCase.feature_id)
            .where(CaseFlowNode.flow_id == flow_id)
            .order_by(CaseFlowNode.position, TestCase.name)
        )
    ).all()
    edges = [
        (row[0], row[1])
        for row in (
            await db.execute(
                select(CaseFlowEdge.case_id, CaseFlowEdge.depends_on_case_id).where(
                    CaseFlowEdge.flow_id == flow_id
                )
            )
        ).all()
    ]
    return nodes, edges


async def merge_flow_into_task(
    db, task: TestTask, flow: CaseFlow, *, replace_dependencies: bool = False
) -> tuple[int, int]:
    """把流程的节点/边合并进任务；返回 (新增用例数, 新增边数)。"""
    if task.status in {"queued", "running"}:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "任务正在执行，无法修改编排")

    nodes, flow_edges = await load_flow_graph(db, flow.id)
    if not nodes:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "编排里还没有用例")
    inactive = [case.name for _, case, _ in nodes if not case.is_active]
    if inactive:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"编排里的用例已停用：{'、'.join(inactive[:5])}",
        )

    existing = {row[0]: row for row in await task_case_meta(db, task.id)}
    features = set(
        (
            await db.execute(
                select(TaskFeature.feature_id).where(TaskFeature.task_id == task.id)
            )
        ).scalars()
    )
    max_position = max((row[1] for row in existing.values()), default=-1)

    added_cases = 0
    for node, case, feature in nodes:
        if node.case_id in existing:
            await db.execute(
                update(TaskCase)
                .where(TaskCase.task_id == task.id, TaskCase.case_id == node.case_id)
                .values(
                    is_flow_node=True,
                    condition=node.condition,
                    repeat_count=node.repeat_count,
                )
            )
        else:
            max_position += 1
            db.add(
                TaskCase(
                    task_id=task.id,
                    case_id=node.case_id,
                    source_feature_id=feature.id,
                    position=max_position,
                    is_flow_node=True,
                    condition=node.condition,
                    repeat_count=node.repeat_count,
                )
            )
            added_cases += 1
        if feature.id not in features:
            db.add(TaskFeature(task_id=task.id, feature_id=feature.id))
            features.add(feature.id)

    if replace_dependencies:
        await db.execute(
            delete(TaskCaseDependency).where(TaskCaseDependency.task_id == task.id)
        )
        existing_edges: set[tuple[uuid.UUID, uuid.UUID]] = set()
    else:
        existing_edges = {
            (row[0], row[1])
            for row in (
                await db.execute(
                    select(
                        TaskCaseDependency.case_id,
                        TaskCaseDependency.depends_on_case_id,
                    ).where(TaskCaseDependency.task_id == task.id)
                )
            ).all()
        }

    added_edges = 0
    for case_id, depends_on in flow_edges:
        if (case_id, depends_on) not in existing_edges:
            db.add(
                TaskCaseDependency(
                    task_id=task.id,
                    case_id=case_id,
                    depends_on_case_id=depends_on,
                )
            )
            added_edges += 1

    await db.flush()
    errors = await validate_task_edges(
        db, task.id, list(existing_edges | set(flow_edges))
    )
    if errors:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "；".join(errors))
    return added_cases, added_edges


async def replace_task_dependencies(
    db, task: TestTask, edges: list[tuple[uuid.UUID, uuid.UUID]]
) -> None:
    if task.status in {"queued", "running"}:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "任务正在执行，无法修改编排")
    errors = await validate_task_edges(db, task.id, edges)
    if errors:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "；".join(errors))

    await db.execute(
        delete(TaskCaseDependency).where(TaskCaseDependency.task_id == task.id)
    )
    for case_id, depends_on in edges:
        db.add(
            TaskCaseDependency(
                task_id=task.id,
                case_id=case_id,
                depends_on_case_id=depends_on,
            )
        )
    if edges:
        involved = {case_id for edge in edges for case_id in edge}
        await db.execute(
            update(TaskCase)
            .where(TaskCase.task_id == task.id, TaskCase.case_id.in_(involved))
            .values(is_flow_node=True)
        )
    await db.flush()