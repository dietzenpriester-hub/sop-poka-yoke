"""导出待人工标注的单件原帧与裁剪图，不把判定转换成真值。"""

import argparse
import json
import sys
from pathlib import Path

import cv2
from loguru import logger

sys.path.insert(0, str(Path(__file__).resolve().parent))
from run_workflow_video import write_frames  # noqa: E402
from src.inference.model_manager import ModelManager  # noqa: E402
from src.inference.slot_classifier import crop  # noqa: E402


def export_pack(
    report: dict,
    video: Path,
    output: Path,
    results: tuple[str, ...] = ("NG", "REVIEW"),
    match_every: int = 1,
) -> dict:
    if output.exists():
        raise FileExistsError("拒绝覆盖已有目录")
    if (
        report.get("report_schema") != "workflow_report.v1"
        or report.get("release_allowed") is not False
        or not report.get("recording_id")
        or not report.get("sop_revision")
        or not report.get("key_frames")
        or report.get("result") not in results
        or match_every < 1
    ):
        raise ValueError("不是所选旁路报告或缺少来源")
    if (
        video.suffix.lower() not in (".mp4", ".avi", ".mov", ".mkv")
        or ModelManager._sha256_file(video) != report["video_sha256"]
    ):
        raise ValueError("原片与报告摘要不一致")
    frames = report["key_frames"]
    if not all(type(i) is int and i >= 0 for i in frames):
        raise ValueError("帧号无效")
    if report["result"] == "MATCH":
        frames = frames[::match_every]
    output.mkdir(parents=True, exist_ok=False)
    for name in ("images", "labels", "roi"):
        (output / name).mkdir()
    paths = write_frames(video, frames, output / "images")
    manifest = {
        k: report[k]
        for k in (
            "video_sha256",
            "recording_id",
            "sop_revision",
            "calibration_revision",
        )
    }
    manifest.update(
        human_confirmed=False,
        ground_truth_source="pending_human_review",
        manifest_role="draft",
        source_group=report["recording_id"],
        frames=[],
    )
    for index, name in paths.items():
        image = cv2.imread(str(output / "images" / name))
        (output / "labels" / Path(name).with_suffix(".txt")).touch(exist_ok=False)
        crops = []
        for j, (slot, roi) in enumerate(report["slots"].items()):
            path = f"roi/{index:08d}-{j}.png"
            if not cv2.imwrite(str(output / path), crop(image, roi)):
                raise OSError("ROI 保存失败")
            crops.append(dict(slot_id=slot, roi=roi, path=path, label=None))
        manifest["frames"].append(
            dict(frame_index=index, image="images/" + name, crops=crops)
        )
    (output / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    draft = {
        "manifest_version": "reference_blind.v1",
        "manifest_role": "draft",
        "evidence_domain": "pending_human_review",
        "replay_fps": 10,
        "offline_candidate": "segment_start_anchor",
        "human_confirmed": False,
        "ground_truth_source": "pending_human_review",
        "notes": [
            "本文件是训练包导出的待人工补全草稿，不是现场证据，不能拿来出验收结论。",
            "真值只填人工看片结果。禁止把历史报警或旁路判定写成真值。",
            "补全参考、调参、盲测分组与素材后，再把 manifest_role 改为 ready。",
        ],
        "sop": {
            "sop_id": "待填",
            "sop_version": report.get("sop_revision") or "待填",
            "station_id": "待填-工位",
            "camera_id": "待填-机位",
        },
        "isolation": {
            "reference_recording_groups": ["REC-REF-待人工确认"],
            "tuning_recording_groups": ["REC-TUNE-待人工确认"],
            "note": "盲测案例不得使用上列分组。源片切分后的衍生文件仍填原片分组。",
        },
        "references": [],
        "tuning_materials": [],
        "cases": [],
        "source": {
            "recording_id": report["recording_id"],
            "video_sha256": report["video_sha256"],
            "calibration_revision": report.get("calibration_revision"),
            "frames": manifest["frames"],
        },
    }
    (output / "blind_manifest_draft.json").write_text(json.dumps(draft, ensure_ascii=False, indent=2))
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("report", "video", "output"):
        parser.add_argument("--" + key, type=Path, required=True)
    parser.add_argument(
        "--results",
        nargs="+",
        choices=["NG", "REVIEW", "MATCH"],
        default=["NG", "REVIEW"],
    )
    parser.add_argument("--match-every", type=int, default=1)
    args = parser.parse_args()
    try:
        manifest = export_pack(
            json.loads(args.report.read_text()),
            args.video,
            args.output,
            tuple(args.results),
            args.match_every,
        )
        logger.info("导出 {} 帧，等待人工标注", len(manifest["frames"]))
        return 0
    except (ValueError, OSError, KeyError, TypeError, cv2.error) as exc:
        logger.error("导出失败: {}", exc)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
