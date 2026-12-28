"""SOP 模板管理服务 — 编辑生成新修订，不覆盖已用于开测的旧模板。"""

import re
from copy import deepcopy
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core import protocol as _protocol  # noqa: F401
from shared.fixture_pilot import validate_pilot
from src.models.sop import SOPTemplate
from src.models.learning_task import LearningTask
from src.schemas.sop import SOPCreate, SOPPublishRequest, SOPStepSchema

_REVISION = re.compile(r"^(?P<base>.+)-r(?P<rev>\d+)$")
# 学习产物固定 version=draft；修订后仍留在草稿命名空间，直到管理员显式启用。
_DRAFT_VERSION = re.compile(r"^draft(?:-r(?P<rev>\d+))?$")
_DRAFT_SUPERSEDED = "draft-old"
_DRAFT_PUBLISHED = "draft-pub"
_DRAFT_DISCARDED = "draft-del"
_DRAFT_MARKERS = {_DRAFT_SUPERSEDED, _DRAFT_PUBLISHED, _DRAFT_DISCARDED}


def _next_version(current: str, requested: str) -> str:
    if requested != current:
        return requested
    match = _REVISION.match(current)
    if match:
        return f"{match.group('base')}-r{int(match.group('rev')) + 1}"
    return f"{current}-r2"


def is_unpublished_draft_version(version: str | None) -> bool:
    return bool(version and _DRAFT_VERSION.fullmatch(version))


def is_draft_namespace(version: str | None) -> bool:
    if not version:
        return False
    return is_unpublished_draft_version(version) or version in _DRAFT_MARKERS


def _next_draft_version(current: str) -> str:
    match = _DRAFT_VERSION.fullmatch(current)
    if match and match.group("rev"):
        return f"draft-r{int(match.group('rev')) + 1}"
    return "draft-r2"


def validate_publishable(steps: list[Any] | None, data: SOPPublishRequest) -> tuple[list[dict], dict]:
    """仅使用数据库中的已审核步骤，校验轨迹条件与必检物料。"""
    normalized = []
    for raw in steps or []:
        step = SOPStepSchema.model_validate(deepcopy(raw), strict=True)
        if raw.get("review_status") not in (None, "", "confirmed") or raw.get("human_reviewed") is False:
            raise ValueError("存在未完成人工复核的步骤，不能直接启用")
        if not step.name.strip():
            raise ValueError("步骤名称不能为空")
        if step.evidence_mode in {"geometry", "hybrid"}:
            if step.action_type not in {"pick", "place"} or not step.object_class.strip():
                raise ValueError("轨迹判定需要取起或放置动作及目标类别")
            if not (step.source_roi if step.action_type == "pick" else step.target_roi):
                raise ValueError("轨迹判定缺少对应动作区域")
        normalized.append(step.model_dump())
    if not any(not step["is_optional"] for step in normalized):
        raise ValueError("SOP 至少需要一个必做步骤")
    policy = data.release_policy
    if policy.material_check_required and not policy.required_bom_items:
        raise ValueError("物料检查适用时必须配置必查 BOM 项目")
    if not policy.material_check_required and policy.required_bom_items:
        raise ValueError("物料检查不适用时不能保留必检 BOM 项")
    frozen_policy = policy.model_dump()
    validate_pilot({"steps": normalized, "release_policy": frozen_policy})
    return normalized, frozen_policy


async def _source_task(db: AsyncSession, template: SOPTemplate) -> LearningTask:
    task = (await db.execute(select(LearningTask).where(
        LearningTask.template_id == template.id, LearningTask.status == "confirmed"
    ).with_for_update().execution_options(populate_existing=True))).scalar_one_or_none()
    quality = (task.analysis_detail or {}).get("quality") if task is not None else None
    if not isinstance(quality, dict) or quality.get("passed") is not True or quality.get("manual_reviewed") is not True:
        raise ValueError("缺少已通过人工复核的学习任务")
    return task


async def _lock_template(db: AsyncSession, template: SOPTemplate) -> SOPTemplate:
    return (await db.execute(select(SOPTemplate).where(SOPTemplate.id == template.id)
                             .with_for_update().execution_options(populate_existing=True))).scalar_one()


class SOPService:

    @staticmethod
    async def list_templates(
        db: AsyncSession,
        *,
        skip: int = 0,
        limit: int = 50,
        active_only: bool = True,
    ) -> list[SOPTemplate]:
        q = select(SOPTemplate)
        if active_only:
            q = q.where(SOPTemplate.is_active.is_(True))
        result = await db.execute(q.offset(skip).limit(limit))
        return list(result.scalars().all())

    @staticmethod
    async def list_drafts(
        db: AsyncSession,
        *,
        skip: int = 0,
        limit: int = 50,
    ) -> list[SOPTemplate]:
        """仅返回未发布学习草稿，排除停用模板、历史修订和已消费草稿。"""
        result = await db.execute(
            select(SOPTemplate)
            .join(LearningTask, LearningTask.template_id == SOPTemplate.id)
            .where(SOPTemplate.is_active.is_(False), LearningTask.status == "confirmed",
                   SOPTemplate.version.regexp_match(r"^draft(-r[0-9]+)?$"))
            .order_by(SOPTemplate.id.desc()).offset(skip).limit(limit)
        )
        return list(result.scalars())

    @staticmethod
    async def get_by_id(db: AsyncSession, template_id: int) -> SOPTemplate | None:
        result = await db.execute(
            select(SOPTemplate).where(SOPTemplate.id == template_id)
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def create(db: AsyncSession, data: SOPCreate) -> SOPTemplate:
        if is_draft_namespace(data.version):
            raise ValueError("学习草稿版本号已保留")
        payload = data.model_dump()
        validate_pilot(payload)
        template = SOPTemplate(**payload)
        db.add(template)
        await db.commit()
        await db.refresh(template)
        return template

    @staticmethod
    async def update(
        db: AsyncSession,
        template: SOPTemplate,
        data: SOPCreate,
    ) -> SOPTemplate:
        template = await _lock_template(db, template)
        payload = data.model_dump()
        if "pilot" in (template.release_policy or {}) and "pilot" not in payload["release_policy"]:
            raise ValueError("试点修订不得移除隔离模式")
        validate_pilot(payload)
        keep_active = bool(template.is_active)
        source_version = template.version
        unpublished_draft = (not template.is_active) and is_unpublished_draft_version(source_version)
        template.is_active = False
        if unpublished_draft:
            # 草稿修订仍保持未启用，旧草稿退出待发布列表，避免同一学习产物被重复启用。
            task = await _source_task(db, template)
            next_version = _next_draft_version(source_version)
            template.version = _DRAFT_SUPERSEDED
            keep_active = False
        else:
            if source_version in _DRAFT_MARKERS or is_draft_namespace(payload["version"]):
                raise ValueError("旧草稿、停用或历史版本不能转为新草稿")
            next_version = _next_version(source_version, payload["version"])
        revised = SOPTemplate(
            name=payload["name"],
            version=next_version,
            steps=payload["steps"],
            product_model=payload.get("product_model"),
            description=payload.get("description") or "",
            release_policy=payload["release_policy"],
            is_active=keep_active,
        )
        db.add(revised)
        if unpublished_draft:
            await db.flush()
            task.template_id = revised.id
        await db.commit()
        await db.refresh(revised)
        return revised

    @staticmethod
    async def publish(
        db: AsyncSession,
        template: SOPTemplate,
        data: SOPPublishRequest,
    ) -> SOPTemplate:
        locked = await _lock_template(db, template)
        if data.confirm is not True:
            raise ValueError("启用前必须由管理员显式确认")
        if locked.is_active:
            raise ValueError("模板已启用，不能作为草稿发布")
        if not is_unpublished_draft_version(locked.version):
            raise ValueError("仅未发布的学习草稿可确认启用，停用或历史版本不能复活")

        requested_version = (data.version or "1.0").strip() or "1.0"
        if is_draft_namespace(requested_version):
            raise ValueError("启用版本不能使用草稿版本号")

        task = await _source_task(db, locked)
        normalized_steps, normalized_policy = validate_publishable(locked.steps, data)
        if locked.release_policy and data.release_policy.model_dump() != locked.release_policy:
            raise ValueError("启用策略与已保存修订不符，请先保存并复核草稿")
        published = SOPTemplate(
            name=locked.name,
            version=requested_version,
            steps=normalized_steps,
            product_model=locked.product_model,
            description=locked.description,
            release_policy=normalized_policy,
            is_active=True,
        )
        locked.version = _DRAFT_PUBLISHED
        locked.is_active = False
        db.add(published)
        await db.flush()
        task.template_id = published.id
        await db.commit()
        await db.refresh(published)
        return published

    @staticmethod
    async def soft_delete(db: AsyncSession, template: SOPTemplate) -> None:
        template = await _lock_template(db, template)
        template.is_active = False
        if is_unpublished_draft_version(template.version):
            template.version = _DRAFT_DISCARDED
        await db.commit()
