"""验证 SOP 学习端的 VLM 语义步骤生成能力。

跑的是生产同一条 ``AnalysisPipeline``（五阶段：分段 → YOLO → 逐段 VLM →
步骤组装 → 视觉证据校验 + 指纹绑定），只把 Phase 1 的 MinIO 下载替换为本地文件，
其余链路不做任何改动。

同时记录每个阶段的耗时与 VLM 调用次数，并对产出步骤做可核查性检查：
名称是否落到「无法确认动作」、判据是否为空、required_objects 是否混入背景物、
grounding 置信度是否达标。

用法::

    packages/server/.venv/bin/python scripts/validate_learning_semantics.py \\
        --video /path/to/IMG_9821.MOV --process-name "茶叶罐取放作业"
"""

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SERVER_ROOT = REPO_ROOT / "packages" / "server"
sys.path.insert(0, str(SERVER_ROOT))

from src.services.ai.analysis_pipeline import AnalysisPipeline  # noqa: E402
from src.services.ai.vlm_service import VLMService  # noqa: E402

# 现场背景物不应成为 SOP 必选对象，用于产出质量检查
BACKGROUND_OBJECTS = {
    "person", "人", "手", "操作员", "桌面", "桌子", "table", "desk",
    "keyboard", "键盘", "mouse", "鼠标", "chair", "椅子", "tv", "显示器",
    "laptop", "笔记本电脑", "cell phone", "手机",
}


class CountingVLMService(VLMService):
    """统计 VLM 调用次数与耗时，便于评估端到端成本。"""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.calls: list[dict] = []

    async def _chat(self, prompt: str, images_b64: list[str]) -> str:
        started = time.perf_counter()
        try:
            return await super()._chat(prompt, images_b64)
        finally:
            self.calls.append({
                "images": len(images_b64),
                "prompt_chars": len(prompt),
                "elapsed_sec": round(time.perf_counter() - started, 2),
            })


def audit_steps(steps: list[dict]) -> dict:
    """对生成的步骤做可核查性检查。"""
    total = len(steps)
    unconfirmed = [s for s in steps if s.get("name") == "无法确认动作"]
    empty_ok = [s for s in steps if not str(s.get("ok_criteria") or "").strip()]
    empty_ng = [s for s in steps if not str(s.get("ng_criteria") or "").strip()]
    unsupported = [s for s in steps if s.get("grounding_supported") is False]
    low_confidence = [
        s for s in steps
        if float(s.get("grounding_confidence") or 0.0) < 0.65
    ]
    with_fingerprint = [s for s in steps if s.get("visual_fingerprint")]
    background_hits: list[dict] = []
    for step in steps:
        polluted = [
            obj for obj in (step.get("required_objects") or [])
            if str(obj).strip().lower() in BACKGROUND_OBJECTS
        ]
        if polluted:
            background_hits.append({"index": step.get("index"), "objects": polluted})

    def ratio(items: list) -> float:
        return round(len(items) / total, 4) if total else 0.0

    return {
        "step_count": total,
        "unconfirmed_action": {"count": len(unconfirmed), "rate": ratio(unconfirmed)},
        "empty_ok_criteria": {"count": len(empty_ok), "rate": ratio(empty_ok)},
        "empty_ng_criteria": {"count": len(empty_ng), "rate": ratio(empty_ng)},
        "grounding_unsupported": {"count": len(unsupported), "rate": ratio(unsupported)},
        "grounding_low_confidence": {"count": len(low_confidence), "rate": ratio(low_confidence)},
        "background_object_pollution": {"count": len(background_hits), "details": background_hits},
        "with_visual_fingerprint": {"count": len(with_fingerprint), "rate": ratio(with_fingerprint)},
    }


def strip_heavy_fields(steps: list[dict]) -> list[dict]:
    """去掉 base64 缩略图与指纹向量，便于人工阅读产出。"""
    slim = []
    for step in steps:
        item = {
            key: value for key, value in step.items()
            if key not in {"reference_frame_b64", "visual_fingerprint"}
        }
        fingerprint = step.get("visual_fingerprint") or {}
        item["visual_fingerprint_summary"] = {
            "present": bool(fingerprint),
            "version": fingerprint.get("version"),
            "sample_count": fingerprint.get("sample_count"),
            "roi": fingerprint.get("roi"),
            "duration_sec": fingerprint.get("duration_sec"),
        }
        slim.append(item)
    return slim


async def run(args: argparse.Namespace) -> int:
    video_path = Path(args.video).expanduser().resolve()
    if not video_path.exists():
        print(f"视频不存在: {video_path}", file=sys.stderr)
        return 1

    vlm = CountingVLMService(
        ollama_url=args.ollama_url,
        model=args.model,
        timeout=args.timeout,
    )
    if not await vlm.check_available():
        print(f"VLM 不可用: {args.ollama_url} / {args.model}", file=sys.stderr)
        await vlm.close()
        return 1

    pipeline = AnalysisPipeline(vlm_service=vlm)

    # Phase 1 的唯一改动：用本地文件替代 MinIO 拉取，其余链路保持生产一致
    async def _local_copy(minio_path: str, local_path: str) -> None:
        shutil.copyfile(video_path, local_path)

    pipeline._download_from_minio = _local_copy  # type: ignore[method-assign]

    phase_log: list[dict] = []
    started = time.perf_counter()

    async def progress(percent: float, phase: str, detail: dict) -> None:
        elapsed = time.perf_counter() - started
        phase_log.append({
            "percent": round(percent, 3),
            "phase": phase,
            "elapsed_sec": round(elapsed, 1),
            "detail": detail,
        })
        print(f"  [{elapsed:6.1f}s] {percent:5.0%}  {phase}", flush=True)

    print(f"跑学习管线: {video_path.name} / 工序名「{args.process_name}」", flush=True)
    print(f"  VLM: {args.model} @ {args.ollama_url}", flush=True)
    print()

    try:
        steps = await pipeline.run(
            video_minio_path=f"local/{video_path.name}",
            process_name=args.process_name,
            progress_cb=progress,
        )
    except Exception as exc:  # noqa: BLE001 — 验证脚本需要把失败原因原样记录下来
        print(f"\n管线失败: {type(exc).__name__}: {exc}", file=sys.stderr)
        await vlm.close()
        return 1

    total_elapsed = time.perf_counter() - started
    await vlm.close()

    audit = audit_steps(steps)
    vlm_elapsed = sum(call["elapsed_sec"] for call in vlm.calls)

    output_dir = REPO_ROOT / args.output_dir
    output_dir.mkdir(parents=True, exist_ok=True)
    result_path = output_dir / f"{args.run_id}_semantics.json"
    result_path.write_text(json.dumps({
        "video": str(video_path),
        "process_name": args.process_name,
        "model": args.model,
        "total_elapsed_sec": round(total_elapsed, 1),
        "vlm": {
            "call_count": len(vlm.calls),
            "total_elapsed_sec": round(vlm_elapsed, 1),
            "share_of_total": round(vlm_elapsed / total_elapsed, 3) if total_elapsed else 0.0,
            "slowest_call_sec": max((c["elapsed_sec"] for c in vlm.calls), default=0.0),
            "calls": vlm.calls,
        },
        "audit": audit,
        "phase_log": phase_log,
        "steps": strip_heavy_fields(steps),
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    print()
    print("══ 生成的 SOP 步骤 ══")
    for step in steps:
        name = step.get("name", "")
        confidence = step.get("grounding_confidence")
        supported = step.get("grounding_supported")
        mark = "✓" if supported else "✗"
        span = f"{step.get('start_sec', 0):.1f}-{step.get('end_sec', 0):.1f}s"
        print(f"  {mark} [{step.get('index')}] {name}  ({span}, 置信度 {confidence})")
        description = str(step.get("description") or "").replace("\n", " ")
        print(f"        描述: {description[:90]}")
        print(f"        OK: {str(step.get('ok_criteria') or '（空）')[:80]}")
        print(f"        NG: {str(step.get('ng_criteria') or '（空）')[:80]}")
        print(f"        物体: {step.get('required_objects')}")

    print()
    print("══ 产出质量 ══")
    print(f"  步骤数: {audit['step_count']}")
    print(f"  「无法确认动作」: {audit['unconfirmed_action']['count']} ({audit['unconfirmed_action']['rate']:.1%})")
    print(f"  视觉证据不支持: {audit['grounding_unsupported']['count']} "
          f"({audit['grounding_unsupported']['rate']:.1%})")
    print(f"  置信度 < 0.65: {audit['grounding_low_confidence']['count']} "
          f"({audit['grounding_low_confidence']['rate']:.1%})")
    print(f"  OK 判据为空: {audit['empty_ok_criteria']['count']}")
    print(f"  NG 判据为空: {audit['empty_ng_criteria']['count']}")
    print(f"  背景物污染: {audit['background_object_pollution']['count']}")
    print(f"  已绑定视觉指纹: {audit['with_visual_fingerprint']['count']}")
    print()
    print(f"  总耗时 {total_elapsed:.0f}s，其中 VLM {vlm_elapsed:.0f}s "
          f"（{len(vlm.calls)} 次调用，最慢 {max((c['elapsed_sec'] for c in vlm.calls), default=0):.0f}s）")
    print(f"  结果已写入: {result_path}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="SOP 学习端 VLM 语义能力验证")
    parser.add_argument("--video", required=True)
    parser.add_argument("--process-name", default="标准作业")
    parser.add_argument("--run-id", default="img_9821")
    parser.add_argument("--output-dir", default="eval/results")
    parser.add_argument("--ollama-url", default="http://localhost:11434")
    parser.add_argument("--model", default="qwen3-vl:8b-instruct")
    parser.add_argument("--timeout", type=float, default=600.0)
    args = parser.parse_args()
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
