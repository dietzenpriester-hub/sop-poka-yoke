"""工单管理服务 — 封装工单生命周期与步骤记录查询逻辑。"""

from copy import deepcopy
from datetime import date, datetime, time, timedelta, timezone
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from src.models.workorder import StepRecord, WorkOrder
from src.schemas.workorder import WorkOrderCreate
from src.core import protocol as _protocol  # noqa: F401 — 初始化共享协议路径
from shared.fixture_pilot import is_pilot, validate_pilot
from shared.run_identity import template_revision
from shared.workflow.compat import is_workflow_snapshot
from src.models.sop import SOPTemplate
from src.models.station import Station


class WorkOrderService:
    @staticmethod
    async def list_workorders(
        db: AsyncSession,
        *,
        station_id: int | None = None,
        status: str | None = None,
        sn: str | None = None,
        start_date: date | None = None,
        end_date: date | None = None,
        skip: int = 0,
        limit: int = 50,
        station_codes: list[str] | None = None,
    ) -> tuple[list[WorkOrder], int]:
        q = select(WorkOrder)
        conditions = []
        if station_id is not None:
            conditions.append(WorkOrder.station_id == station_id)
        if status:
            conditions.append(WorkOrder.status == status)
        if sn:
            conditions.append(WorkOrder.sn.icontains(sn))
        if start_date is not None:
            start_dt = datetime.combine(start_date, time.min, tzinfo=timezone.utc)
            conditions.append(WorkOrder.start_time >= start_dt)
        if end_date is not None:
            end_exclusive = datetime.combine(end_date + timedelta(days=1), time.min, tzinfo=timezone.utc)
            conditions.append(WorkOrder.start_time < end_exclusive)
        if station_codes is not None:
            if not station_codes:
                conditions.append(WorkOrder.id == -1)
            else:
                conditions.append(WorkOrder.station_code.in_(station_codes))
        if conditions:
            q = q.where(*conditions)
        count_q = select(func.count(WorkOrder.id))
        if conditions:
            count_q = count_q.where(*conditions)
        total = (await db.execute(count_q)).scalar_one()
        result = await db.execute(q.order_by(WorkOrder.id.desc()).offset(skip).limit(limit))
        return list(result.scalars().all()), total

    @staticmethod
    async def get_by_id(db: AsyncSession, workorder_id: int) -> WorkOrder | None:
        result = await db.execute(select(WorkOrder).where(WorkOrder.id == workorder_id))
        return result.scalar_one_or_none()

    @staticmethod
    async def create(db: AsyncSession, data: WorkOrderCreate, *, isolated_replay: bool = False) -> WorkOrder:
        dump = data.model_dump()
        if not data.station_id or not data.sop_template_id:
            raise ValueError("开测必须绑定工位和已启用的 SOP 模板")
        station = (
            await db.execute(
                select(Station)
                .where(Station.id == data.station_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if station is None:
            raise ValueError("工位不存在")
        active = (
            await db.execute(
                select(WorkOrder.id)
                .where(
                    WorkOrder.station_id == data.station_id,
                    WorkOrder.status.in_(["running", "awaiting_review"]),
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if active is not None:
            raise ValueError("工位已有运行中或待复核工单，请先结束处置")
        template = (
            await db.execute(
                select(SOPTemplate)
                .where(SOPTemplate.id == data.sop_template_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
        if template is None or not template.is_active or not template.steps:
            raise ValueError("SOP 模板不存在、未启用或没有步骤，禁止开测")
        snapshot = deepcopy(
            {
                "id": template.id,
                "name": template.name,
                "version": template.version,
                "steps": template.steps,
                "release_policy": template.release_policy,
            }
        )
        # 缺少策略保持阻断，管理员必须明确适用性和必查物料。
        policy = snapshot.get("release_policy")
        if not isinstance(policy, dict):
            raise ValueError("SOP 尚未配置放行检查策略，请先生成配置完整的新修订")
        if is_workflow_snapshot(snapshot) or is_workflow_snapshot(template.steps) or any(
            isinstance(step, dict) and step.get("capability") for step in (template.steps or [])
        ):
            raise ValueError("workflow.v1 首批仅允许离线旁路，禁止开生产工单")
        if isolated_replay != is_pilot(snapshot):
            raise ValueError("旁路模板只能用于隔离回放，不能与现场工单混用")
        if isolated_replay:
            bind = db.get_bind()
            if bind.dialect.name != "sqlite" or bind.engine.url.database != ":memory:":
                raise ValueError("旁路回放只允许内存 SQLite")
            validate_pilot(snapshot)
            dump["extra"] = {"startup": {"state": "dispatched"}}
        if any(type(policy.get(key)) is not bool for key in ("material_check_required", "completion_check_required")):
            raise ValueError("放行检查适用性必须明确配置")
        items = policy.get("required_bom_items")
        if not isinstance(items, list) or any(not isinstance(item, str) or not item.strip() for item in items):
            raise ValueError("必检 BOM 清单无效")
        if not policy["material_check_required"] and items:
            raise ValueError("物料检查不适用时不能保留必检 BOM 项")
        if not any(isinstance(step, dict) and step.get("is_optional", False) is False for step in template.steps):
            raise ValueError("SOP 至少需要一个必做步骤")
        if policy.get("material_check_required") is True and not policy.get("required_bom_items"):
            raise ValueError("物料检查适用时必须配置必查 BOM 项目")
        from src.models.operations import StationModelPin
        from src.services.calibration_service import active_calibration

        if station.calibration_required:
            calibration = await active_calibration(db, station.id)
            if calibration is None:
                raise ValueError("工位要求相机标定后才能开测")
            snapshot["camera_calibration_revision"] = calibration.revision
        pin = (
            await db.execute(select(StationModelPin).where(StationModelPin.station_id == station.id))
        ).scalar_one_or_none()
        if pin is not None:
            if pin.mode == "active" and not pin.eval_passed:
                raise ValueError("工位模型尚未通过评测，不能按 active 开测")
            snapshot["model_pin"] = {
                "model_key": pin.model_key,
                "version": pin.version,
                "mode": pin.mode,
                "eval_passed": bool(pin.eval_passed),
            }
        wo = WorkOrder(
            **dump,
            run_id=str(uuid4()),
            station_code=station.edge_device_id or str(station.id),
            template_snapshot=snapshot,
            template_revision=template_revision(snapshot),
        )
        db.add(wo)
        await db.commit()
        await db.refresh(wo)
        return wo

    @staticmethod
    async def complete(db: AsyncSession, wo: WorkOrder) -> None:
        from src.services.release_gate import require_release

        # 所有入口使用同一门禁；对运行行加锁，避免并发完工与记录写入交叉。
        wo = (
            await db.execute(
                select(WorkOrder)
                .where(WorkOrder.id == wo.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).scalar_one()
        if wo.status not in {"running", "awaiting_review"}:
            raise ValueError("仅运行中或待复核工单可申请检验合格")
        await require_release(db, wo)
        wo.status = "done"
        wo.end_time = datetime.now(timezone.utc)
        wo.extra = {**(wo.extra or {}), "release_blockers": []}
        from src.services.outbox_service import replace_disposition

        await replace_disposition(db, wo, "release")
        await db.commit()

    @staticmethod
    async def delete(db: AsyncSession, wo: WorkOrder) -> None:
        from sqlalchemy import func as sqlfunc

        from src.models.alert import AlertEvent
        from src.models.completion_check import CompletionCheck
        from src.models.material_check import MaterialCheck
        from src.models.override_log import OverrideLog

        wo_id = wo.id
        step_cnt = (
            await db.execute(select(func.count(StepRecord.id)).where(StepRecord.workorder_id == wo_id))
        ).scalar_one()
        if int(step_cnt) > 0:
            n = int(step_cnt)
            raise ValueError(f"工单存在关联步骤记录；删除将级联删除 {n} 条步骤记录，请先处理关联数据再删除")
        for model, label in [
            (AlertEvent, "报警"),
            (MaterialCheck, "物料校验"),
            (CompletionCheck, "完工检验"),
            (OverrideLog, "强制放行"),
        ]:
            cnt = (await db.execute(select(sqlfunc.count(model.id)).where(model.workorder_id == wo_id))).scalar_one()
            if cnt > 0:
                raise ValueError(f"工单存在关联{label}记录（{cnt} 条），请先处理关联数据再删除")
        await db.delete(wo)
        await db.commit()

    @staticmethod
    async def get_step_records(db: AsyncSession, workorder_id: int) -> list[StepRecord]:
        result = await db.execute(
            select(StepRecord).where(StepRecord.workorder_id == workorder_id).order_by(StepRecord.step_index)
        )
        return list(result.scalars().all())
