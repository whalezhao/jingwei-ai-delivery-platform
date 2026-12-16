"""OpenAPI 导入和接口用例的入参绑定。

Vega 适配：作用域从 aster 的项目改为 vega 系统（system_id）—— 用例通过
Feature.system_id 归属系统，和 flows / 执行侧的分片口径一致。
"""

import uuid
from datetime import UTC, date, datetime
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import select

from ..case_versions import snapshot_case
from ..deps import CurrentPerson, DbSession, require_case_access, require_system_access
from ..models import CaseFlow, CaseFlowEdge, ExternalLink, Feature, TestCase
from ..openapi_import import (
    OpenApiError,
    add_capture,
    apply_bindings,
    binding_targets,
    capture_names,
    field_name,
    parse_spec,
    response_fields,
)
from ..schemas import (
    BindingContextOut,
    BindingFieldOut,
    BindingsIn,
    BindingSourceOut,
    BindingTargetOut,
    OpenApiImportIn,
    OpenApiImportOut,
    OpenApiOperationOut,
    OpenApiPreviewIn,
    OpenApiPreviewOut,
    TestCaseOut,
)
from ..yamlcheck import validate as validate_yaml

router = APIRouter(tags=["api-testing"])

PROVIDER = "openapi"


async def _case_system(db, case: TestCase) -> int:
    return (
        await db.execute(select(Feature.system_id).where(Feature.id == case.feature_id))
    ).scalar_one()


@router.post(
    "/api/systems/{system_id}/openapi/preview",
    response_model=OpenApiPreviewOut,
)
async def preview_openapi(
    system_id: int,
    body: OpenApiPreviewIn,
    person: CurrentPerson,
    db: DbSession,
) -> OpenApiPreviewOut:
    await require_system_access(db, system_id, person)
    try:
        spec = parse_spec(body.spec)
    except OpenApiError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    links = {
        link.external_id: link
        for link in (
            await db.execute(
                select(ExternalLink).where(
                    ExternalLink.system_id == system_id,
                    ExternalLink.provider == PROVIDER,
                    ExternalLink.external_type == "operation",
                )
            )
        ).scalars()
    }
    cases = {
        case.id: case
        for case in (
            await db.execute(
                select(TestCase).where(
                    TestCase.id.in_([link.local_id for link in links.values()])
                )
            )
        ).scalars()
    }
    operations = []
    for item in spec.operations:
        link = links.get(item.id)
        case = cases.get(link.local_id) if link is not None else None
        changes: list[str] = []
        if case is not None and link is not None:
            old_schema = (link.meta or {}).get("response_schema")
            if old_schema is not None:
                old_paths = {field["path"] for field in response_fields(old_schema)}
                new_paths = {field["path"] for field in response_fields(item.response_schema)}
                changes = [f"+ {path}" for path in sorted(new_paths - old_paths)]
                changes += [f"- {path}" for path in sorted(old_paths - new_paths)]
        operations.append(
            OpenApiOperationOut(
                id=item.id,
                method=item.method,
                path=item.path,
                summary=item.summary,
                feature=item.feature,
                existing=case is not None,
                changes=changes,
            )
        )
    return OpenApiPreviewOut(
        title=spec.title,
        version=spec.version,
        total=len(operations),
        existing=sum(1 for item in operations if item.existing),
        operations=operations,
    )


@router.post(
    "/api/systems/{system_id}/openapi/import",
    response_model=OpenApiImportOut,
)
async def import_openapi(
    system_id: int,
    body: OpenApiImportIn,
    person: CurrentPerson,
    db: DbSession,
) -> OpenApiImportOut:
    await require_system_access(db, system_id, person, "edit")
    try:
        spec = parse_spec(body.spec)
    except OpenApiError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    wanted = set(body.operation_ids or [item.id for item in spec.operations])
    selected = [item for item in spec.operations if item.id in wanted]

    if body.feature_id is not None:
        container = await db.get(Feature, body.feature_id)
        if container is None or container.system_id != system_id:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "目标功能不属于这个系统")
        container_id = container.id
        container_name = container.name
        features_created = 0
    else:
        container_name = f"openapi接口导入-{date.today().isoformat()}"
        container = (
            await db.execute(
                select(Feature).where(
                    Feature.system_id == system_id,
                    Feature.parent_id.is_(None),
                    Feature.name == container_name,
                )
            )
        ).scalar_one_or_none()
        if container is None:
            container = Feature(
                system_id=system_id,
                parent_id=None,
                name=container_name,
                stage="in_iteration",
                created_by=person.id,
            )
            db.add(container)
            await db.flush()
            features_created = 1
        else:
            features_created = 0
        container_id = container.id

    materials: list[dict] = []
    for item in selected:
        materials.append(
            {
                "id": item.id,
                "yaml": item.yaml_text,
                "summary": item.summary,
                "description": item.description or item.summary,
                "schema": item.response_schema,
                "method": item.method,
                "path": item.path,
            }
        )
        if body.generate_negative and item.negative_yaml:
            materials.append(
                {
                    "id": f"{item.id}#negative",
                    "yaml": item.negative_yaml,
                    "summary": item.negative_summary or f"{item.summary}（缺少必填参数）",
                    "description": f"{item.description or item.summary}（负向：缺少必填参数）",
                    "schema": None,
                    "method": item.method,
                    "path": item.path,
                }
            )

    links = {
        link.external_id: link
        for link in (
            await db.execute(
                select(ExternalLink).where(
                    ExternalLink.system_id == system_id,
                    ExternalLink.provider == PROVIDER,
                    ExternalLink.external_type == "operation",
                    ExternalLink.external_id.in_([item["id"] for item in materials]),
                )
            )
        ).scalars()
    }
    names = {
        (feature_id, name)
        for feature_id, name in (
            await db.execute(
                select(TestCase.feature_id, TestCase.name)
                .join(Feature, Feature.id == TestCase.feature_id)
                .where(Feature.system_id == system_id)
            )
        ).all()
    }

    cases_created = 0
    cases_updated = 0
    cases_skipped = 0

    for material in materials:
        feature_id = container_id
        external_id = material["id"]
        link = links.get(external_id)
        if link is not None:
            case = await db.get(TestCase, link.local_id)
            if case is not None:
                await snapshot_case(
                    db,
                    case,
                    source="backfill",
                    note=f"OpenAPI 重新导入 {material['method']} {material['path']}",
                    user_id=person.id,
                )
                case.yaml_content = material["yaml"]
                case.description = material["description"]
                case.updated_by = person.id
                link.updated_at = datetime.now(UTC)
                link.meta = {"response_schema": material["schema"]}
                cases_updated += 1
                continue

        name = (material["summary"] or f"{material['method']} {material['path']}")[:128]
        if (feature_id, name) in names:
            suffix = f" [{external_id}]"
            name = f"{name[: 128 - len(suffix)]}{suffix}"
        names.add((feature_id, name))
        case_id = uuid.uuid4()
        db.add(
            TestCase(
                id=case_id,
                feature_id=feature_id,
                name=name,
                description=material["description"],
                yaml_content=material["yaml"],
                defect_ids=external_id,
                created_by=person.id,
            )
        )
        if link is None:
            db.add(
                ExternalLink(
                    system_id=system_id,
                    provider=PROVIDER,
                    external_type="operation",
                    external_id=external_id,
                    local_type="case",
                    local_id=case_id,
                    meta={"response_schema": material["schema"]},
                )
            )
        else:
            link.local_id = case_id
            link.meta = {"response_schema": material["schema"]}
            link.updated_at = datetime.now(UTC)
        cases_created += 1

    await db.commit()
    return OpenApiImportOut(
        feature_id=container_id,
        feature_name=container_name,
        features_created=features_created,
        cases_created=cases_created,
        cases_updated=cases_updated,
        cases_skipped=cases_skipped,
    )


async def _binding_sources(db, case_ids: set[uuid.UUID]) -> list[BindingSourceOut]:
    if not case_ids:
        return []
    cases = list(
        (await db.execute(select(TestCase).where(TestCase.id.in_(case_ids)))).scalars()
    )
    links = {
        link.local_id: link
        for link in (
            await db.execute(
                select(ExternalLink).where(
                    ExternalLink.provider == PROVIDER,
                    ExternalLink.external_type == "operation",
                    ExternalLink.local_id.in_(case_ids),
                )
            )
        ).scalars()
    }
    captured = {case.id: capture_names(case.yaml_content) for case in cases}
    systems = dict(
        (
            await db.execute(
                select(TestCase.id, Feature.system_id)
                .join(Feature, Feature.id == TestCase.feature_id)
                .where(TestCase.id.in_(case_ids))
            )
        ).all()
    )
    used = {name for names in captured.values() for name in names}
    sources: list[BindingSourceOut] = []
    for case in cases:
        link = links.get(case.id)
        schema = (link.meta or {}).get("response_schema") if link else None
        fields: list[BindingFieldOut] = []
        seen: set[str] = set()
        for item in response_fields(schema):
            name = field_name(item["path"])
            while name in used and name not in captured[case.id]:
                name = f"{name}_2"[:64]
            used.add(name)
            if name in seen:
                continue
            seen.add(name)
            fields.append(
                BindingFieldOut(
                    name=name,
                    label=item["label"],
                    jsonpath=item["path"],
                    step=0,
                    existing=name in captured[case.id],
                )
            )
        for name in captured[case.id]:
            if name not in seen:
                fields.append(
                    BindingFieldOut(
                        name=name,
                        label=name,
                        jsonpath=None,
                        step=0,
                        existing=True,
                    )
                )
        sources.append(
            BindingSourceOut(
                case_id=case.id,
                system_id=systems.get(case.id),
                case_name=case.name,
                variables=captured[case.id],
                fields=fields,
                schema_missing=bool(link is not None and not schema),
            )
        )
    return sources


async def _flow(db, flow_id: uuid.UUID, person: CurrentPerson) -> CaseFlow:
    flow = await db.get(CaseFlow, flow_id)
    if flow is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "编排不存在")
    await require_system_access(db, flow.system_id, person)
    return flow


@router.get(
    "/api/case-flows/{flow_id}/cases/{case_id}/binding-context",
    response_model=BindingContextOut,
)
async def binding_context(
    flow_id: uuid.UUID,
    case_id: uuid.UUID,
    person: CurrentPerson,
    db: DbSession,
) -> BindingContextOut:
    flow = await _flow(db, flow_id, person)
    case = await require_case_access(db, case_id, person)
    edges = (
        await db.execute(
            select(CaseFlowEdge.case_id, CaseFlowEdge.depends_on_case_id).where(
                CaseFlowEdge.flow_id == flow.id
            )
        )
    ).all()
    reverse: dict[uuid.UUID, set[uuid.UUID]] = {}
    for child, parent in edges:
        reverse.setdefault(child, set()).add(parent)
    ancestors: set[uuid.UUID] = set()
    stack = list(reverse.get(case_id, set()))
    while stack:
        current = stack.pop()
        if current in ancestors:
            continue
        ancestors.add(current)
        stack.extend(reverse.get(current, set()))
    sources = await _binding_sources(db, ancestors)
    targets = [
        BindingTargetOut(
            step=item["step"],
            target=item["target"],
            current=item["current"],
            source=item["source"],
        )
        for item in binding_targets(case.yaml_content)
    ]
    return BindingContextOut(targets=targets, sources=sources)


@router.get(
    "/api/cases/{case_id}/binding-context",
    response_model=BindingContextOut,
)
async def case_binding_context(
    case_id: uuid.UUID,
    person: CurrentPerson,
    db: DbSession,
    upstream_ids: Annotated[list[uuid.UUID] | None, Query()] = None,
) -> BindingContextOut:
    """未保存的新编排没有 flow_id，前端直接传当前图里的上游用例 id。"""
    upstream_ids = upstream_ids or []
    case = await require_case_access(db, case_id, person)
    system_id = await _case_system(db, case)
    # 只认同系统的上游：跨系统的变量传递在 vega 是一次执行一个系统，传不过去
    upstream_ids = list(
        (
            await db.execute(
                select(TestCase.id)
                .join(Feature, Feature.id == TestCase.feature_id)
                .where(
                    TestCase.id.in_(upstream_ids),
                    Feature.system_id == system_id,
                )
            )
        ).scalars()
    )
    sources = await _binding_sources(db, set(upstream_ids))
    targets = [
        BindingTargetOut(
            step=item["step"],
            target=item["target"],
            current=item["current"],
            source=item["source"],
        )
        for item in binding_targets(case.yaml_content)
    ]
    return BindingContextOut(targets=targets, sources=sources)


@router.put("/api/cases/{case_id}/bindings", response_model=TestCaseOut)
async def save_bindings(
    case_id: uuid.UUID,
    body: BindingsIn,
    person: CurrentPerson,
    db: DbSession,
) -> TestCaseOut:
    case = await require_case_access(db, case_id, person)
    system_id = await _case_system(db, case)

    for capture in body.captures:
        upstream = await db.get(TestCase, capture.case_id)
        if upstream is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "上游用例不存在")
        if await _case_system(db, upstream) != system_id:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "上游用例不属于这个系统")
        try:
            upstream_yaml = add_capture(
                upstream.yaml_content,
                capture.step,
                capture.name,
                capture.jsonpath,
            )
        except OpenApiError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
        errors, _ = validate_yaml(upstream_yaml)
        if errors:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "；".join(errors))
        await snapshot_case(
            db,
            upstream,
            source="backfill",
            note="为编排绑定添加响应捕获",
            user_id=person.id,
        )
        upstream.yaml_content = upstream_yaml
        upstream.updated_by = person.id

    try:
        yaml_text = apply_bindings(
            case.yaml_content,
            [item.model_dump() for item in body.bindings],
        )
    except Exception as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    errors, _ = validate_yaml(yaml_text)
    if errors:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "；".join(errors))
    await snapshot_case(
        db,
        case,
        source="backfill",
        note="保存接口入参绑定",
        user_id=person.id,
    )
    case.yaml_content = yaml_text
    case.updated_by = person.id
    await db.commit()
    return TestCaseOut.model_validate(case)