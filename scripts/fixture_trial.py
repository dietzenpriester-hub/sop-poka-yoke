"""整单隔离回放：服务端内存库 + 边缘独立解释器。无生产生命周期或出站调度。"""

import argparse
import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from fixture_capture import check_inputs
from fixture_score import score, summarize
from pilot_baseline import ROOT, fingerprint, sha

sys.path.insert(0, str(ROOT / "packages/server"))
from src.core.database import Base  # noqa: E402
from src.models.operations import IntegrationOutbox  # noqa: E402
from src.models.station import Station  # noqa: E402
from src.schemas.sop import SOPCreate  # noqa: E402
from src.schemas.workorder import WorkOrderCreate  # noqa: E402
from src.services.edge_ingest_service import (  # noqa: E402
    acknowledge_pilot_start, ingest_completion_report, ingest_material_report, ingest_step_record,
)
from src.services.release_gate import evaluate_release  # noqa: E402
from src.services.sop_service import SOPService  # noqa: E402
from src.services.workorder_service import WorkOrderService  # noqa: E402
from shared.fixture_pilot import is_pilot, validate_pilot  # noqa: E402


def edge(request: dict) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("SOP_", "PYTHON"))}
    proc = subprocess.run(
        [ROOT / "packages/edge/.venv/bin/python", "-B", ROOT / "scripts/fixture_edge.py"],
        cwd=ROOT, env=env, input=json.dumps(request, allow_nan=False),
        capture_output=True, text=True, timeout=600,
    )
    if proc.returncode != 0:
        raise RuntimeError("边缘回放失败：" + proc.stderr.strip().split("\n")[-1][:250])
    return json.loads(proc.stdout)


async def cycle(template: dict, station: str, sn: str, source: dict) -> dict:
    started = time.perf_counter()
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(engine, expire_on_commit=False)() as db:
            device = Station(name="旁路回放", edge_device_id=station)
            db.add(device)
            sop = await SOPService.create(db, SOPCreate.model_validate(template))
            wo = await WorkOrderService.create(
                db, WorkOrderCreate(sn=sn, station_id=device.id, sop_template_id=sop.id), isolated_replay=True,
            )
            command = {"station_code": station, "work_order_sn": sn, "workorder_id": wo.id,
                       "run_id": wo.run_id, "sop_template_id": sop.id,
                       "template_snapshot": wo.template_snapshot, "template_revision": wo.template_revision}
            trace = edge({**source, "command": command, "station": station, "scan": sn})
            if not await acknowledge_pilot_start(db, station, trace["started"]):
                raise RuntimeError("模拟启动未确认")
            handlers = {"step": ingest_step_record, "material": ingest_material_report,
                        "completion": ingest_completion_report}
            for msg in trace["messages"]:
                if not await handlers[msg["kind"]](db, station, msg["payload"]):
                    raise RuntimeError("模拟证据未被接收")
            outbox = (await db.execute(select(IntegrationOutbox))).scalars().all()
            if any(row.status != "simulated" for row in outbox):
                raise RuntimeError("隔离失败：生成了可投递处置，立即停止")
            return {**trace, "status": wo.status, "blockers": await evaluate_release(db, wo),
                    "processing_sec": round(time.perf_counter() - started, 3)}
    finally:
        await engine.dispose()


def readiness(doc: dict, root: Path, *, tuning: bool = False) -> list[str]:
    errors = check_inputs(doc, root, tuning=tuning)
    template = doc["template"]
    try:
        if not is_pilot(template):
            raise ValueError("需要显式试点策略")
        validate_pilot(template)
        SOPCreate.model_validate(template)
        if len(template["steps"]) != 3 or any(
            step.get("evidence_mode") != "geometry" or step.get("action_type") != action
            or not step.get("object_class") or not step.get("source_roi" if action == "pick" else "target_roi")
            for step, action in zip(template["steps"], ("pick", "place", "place"), strict=True)
        ):
            raise ValueError("治具试点需要三个已标定的几何步骤：取、放、移放")
    except ValueError as exc:
        errors.append(str(exc)[:200])
    model = ROOT / "models/yolo/yolox_tiny.onnx"
    if not model.is_file() or sha(model) != doc.get("detector_sha256"):
        errors.append("检测模型文件缺失或指纹不符")
    return errors


async def main() -> None:
    parser = argparse.ArgumentParser()
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--smoke", action="store_true")
    modes.add_argument("--check", type=Path)
    modes.add_argument("--tune", type=Path, help="仅回放调参原片，不打开盲测视频")
    modes.add_argument("--blind", type=Path)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--manifest-sha256")
    parser.add_argument("--local-vlm", action="store_true", help="仅在批准后使用本机 127.0.0.1:11434 的离线模型")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.smoke:
        from fixture_sim import template

        trace = await cycle(template(), "SIM", "SIM-01", {"mode": "simulation"})
        if trace["status"] != "done" or trace["blockers"] or trace["material_samples"] != 15:
            raise SystemExit(f"合成回放未通过：{trace['blockers']}")
        print("合成整单通过：扫码、3 步、15 次物料、2 项完工、内存门禁；无真实设备、无现场结论。")
        return
    path = (args.check or args.tune or args.blind).resolve()
    digest = sha(path)
    doc = json.loads(path.read_text(encoding="utf-8"))
    errors = readiness(doc, path.parent, tuning=bool(args.tune))
    if errors:
        print(json.dumps({"status": "not_ready", "errors": len(errors), "first": errors[:12],
                          "field_acceptance": False}, ensure_ascii=False))
        raise SystemExit(2)
    if args.check:
        print(f"清单结构与原片哈希检查通过（未回放），SHA256：{digest}")
        return
    if not args.output or args.output.exists() or args.output.suffix != ".json":
        parser.error("需要新的 JSON 输出文件，不能覆盖已有记录")
    if args.local_vlm and "cloud" in doc["vlm_model"].lower():
        parser.error("仅允许本机离线模型")
    if args.blind:
        if not args.baseline or args.manifest_sha256 != digest:
            parser.error("需要已审核基线和与清单一致的 --manifest-sha256")
        baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
        if fingerprint() != baseline:
            raise SystemExit("代码、依赖或模型发生改变，拒绝回放")
    rows = []
    for case in doc["tuning_recordings" if args.tune else "cases"]:
        source = {"mode": "offline_video", "path": str((path.parent / case["path"]).resolve()),
                  "sha256": case["sha256"], "detector_sha256": doc["detector_sha256"],
                  "local_vlm": args.local_vlm, "vlm_model": doc["vlm_model"]}
        trace = await cycle(doc["template"], doc["station"], case["id"], source)
        if args.tune:
            rows.append({"id": case["id"], **trace})
            continue
        try:
            rows.append(score(case, trace))
        except ValueError as exc:
            rows.append({"id": case["id"], "verdict": "invalid", "reason": str(exc)})
    if sha(path) != digest or (args.blind and fingerprint() != baseline):
        raise SystemExit("回放期间输入或版本改变，拒绝出具结果")
    result = ({"decision": "tuning_only", "reasons": ["调参集不做盲测评价"], "field_acceptance": False}
              if args.tune else summarize(rows, doc, local_vlm=args.local_vlm))
    result.update(cases=rows, manifest_sha256=digest, baseline_sha256=sha(args.baseline) if args.blind else None,
                  sop_version=doc["template"]["version"], detector_sha256=doc["detector_sha256"],
                  vlm_model=doc["vlm_model"] if args.local_vlm else None)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2, allow_nan=False)
    print(result["decision"], result["reasons"])


if __name__ == "__main__":
    asyncio.run(main())
