"""治具试点采集包：任务配额不是人工真值，不据此推断通过率。"""

import argparse
import base64
import json
import math
import re
from pathlib import Path

from pilot_baseline import ROOT, sha

QUOTAS = {"normal": 60, "missed": 20, "wrong_order": 20, "wrong_action": 20}


def build_manifest() -> dict:
    doc = json.loads((ROOT / "eval/fixture_pilot.example.json").read_text(encoding="utf-8"))

    def slot(name: str) -> dict:
        return {"id": name, "group": "", "path": f"originals/{name}.mp4", "sha256": "", "cfr": False}

    doc["reference_recordings"] = [slot("REF-01")]
    doc["tuning_recordings"] = [slot(f"TUNE-{i:02}") for i in range(1, 11)]
    for scene, count in QUOTAS.items():
        for i in range(1, count + 1):
            doc["cases"].append({
                **slot(f"{scene}-{i:02}"), "planned_scene": scene, "scene": None,
                "operator_code": "", "speed": None, "short_occlusion": None,
                "ground_truth_source": None, "confirmed_by": "", "reviewed_by": "",
                "completion_sec": None, "step_completion_sec": [None, None, None],
            })
    return doc


def positive(value: object) -> bool:
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def check_inputs(doc: dict, root: Path, *, tuning: bool = False) -> list[str]:
    """每例一份独立原片。只允许清单目录内文件，按原始录制组和内容双重去重。"""
    errors = []
    if not tuning and doc.get("role") != "independent_field":
        errors.append("未切换到人工确认的独立采集清单")
    for key in ("station", "camera", "product", "quality_approval", "process_approval", "vlm_model"):
        text = doc.get(key)
        if not isinstance(text, str) or not text.strip() or text in ("FIXTURE-DEMO", "CAM-DEMO", "样件占位"):
            errors.append(f"未确认 {key}")
    for key in ("cycle_sec", "max_confirmation_sec"):
        if not positive(doc.get(key)):
            errors.append(f"未确认 {key}")
    if not re.fullmatch("[a-f0-9]{64}", str(doc.get("detector_sha256"))):
        errors.append("缺少检测模型指纹")
    if not doc.get("reference_recordings") or len(doc.get("tuning_recordings", [])) < 10:
        errors.append("至少需要独立参考原片和 10 条调试录像")
    if not tuning and not doc.get("cases"):
        errors.append("没有盲测案例")
    groups, hashes, ids = set(), set(), set()
    for role in ("reference_recordings", "tuning_recordings", "cases"):
        if tuning and role == "cases":
            continue
        for row in doc.get(role, []):
            uid, group = row["id"], row["group"]
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", uid) or uid in ids:
                errors.append(f"{uid}：案例编号重复或无效")
            ids.add(uid)
            if not isinstance(group, str) or not group.strip() or group.strip() in groups:
                errors.append(f"{uid}：原始录制分组缺失或重复")
            else:
                groups.add(group.strip())
            path = (root / row["path"]).resolve()
            if (Path(row["path"]).is_absolute() or not path.is_relative_to(root.resolve())
                    or path.suffix.lower() not in {".mp4", ".mov", ".avi", ".mkv"}
                    or not path.is_file() or row.get("cfr") is not True):
                errors.append(f"{uid}：需要目录内恒定帧率原片")
            elif row["sha256"] in hashes or sha(path) != row["sha256"]:
                errors.append(f"{uid}：原片重复或 SHA256 不匹配")
            else:
                hashes.add(row["sha256"])
            if role != "cases":
                continue
            names = [str(row.get(key) or "").strip() for key in ("confirmed_by", "reviewed_by")]
            if (row.get("ground_truth_source") != "human_annotation" or not all(names)
                    or names[0] == names[1] or row.get("scene") not in QUOTAS):
                errors.append(f"{uid}：缺少现场人工真值或独立复核")
            if (not str(row.get("operator_code") or "").strip() or row.get("speed") not in ("normal", "fast", "slow")
                    or type(row.get("short_occlusion")) is not bool):
                errors.append(f"{uid}：人员代号、速度或遮挡标注缺失")
            steps = row.get("step_completion_sec")
            finish = row.get("completion_sec")
            if not isinstance(steps, list) or len(steps) != 3 or any(
                t is not None and not positive(t) for t in steps
            ):
                errors.append(f"{uid}：必须逐步标注实际完成时刻或 null")
            elif row["scene"] == "normal":
                if not positive(finish) or not all(steps) or not steps[0] < steps[1] < steps[2] <= finish:
                    errors.append(f"{uid}：正常周期时间轴无效")
            elif finish is not None:
                errors.append(f"{uid}：错误周期不得标为正常完工")
    return errors


def prepare(path: Path, output: Path, *, include_blind: bool) -> dict:
    """只计算实际文件的摘要，不自动确认来源、人工判定或审批。"""
    if path.resolve().parent != output.resolve().parent:
        raise ValueError("输出必须与原清单同目录")
    doc = json.loads(path.read_text(encoding="utf-8"))
    root = path.resolve().parent
    for role in ("reference_recordings", "tuning_recordings", "cases"):
        if role == "cases" and not include_blind:
            continue
        for row in doc[role]:
            media = (root / row["path"]).resolve()
            if not media.is_relative_to(root) or not media.is_file():
                raise ValueError(f"{row['id']}：未找到目录内原片")
            digest = sha(media)
            if row.get("sha256") and row["sha256"] != digest:
                raise ValueError(f"{row['id']}：原片已变更")
            row["sha256"] = digest
    photo = (root / "product.png").resolve()
    if not photo.is_relative_to(root) or not photo.is_file() or photo.stat().st_size > 2_100_000:
        raise ValueError("需要清单目录内的成品参考图 product.png（不超过 2.1 MB）")
    photo_b64 = base64.b64encode(photo.read_bytes()).decode("ascii")
    pilot = doc["template"]["release_policy"]["pilot"]
    if pilot["reference_b64"] and photo_b64 != pilot["reference_b64"]:
        raise ValueError("成品图变更须重新审核模板")
    pilot["reference_b64"] = photo_b64
    model = sha(ROOT / "models/yolo/yolox_tiny.onnx")
    if doc.get("detector_sha256") and doc["detector_sha256"] != model:
        raise ValueError("检测模型已变更")
    doc["detector_sha256"] = model
    return doc


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--prepare", type=Path, help="从原清单生成含文件指纹及成品图的新副本")
    parser.add_argument("--include-blind", action="store_true", help="仅封存盲测集时使用")
    args = parser.parse_args()
    data = prepare(args.prepare, args.output, include_blind=args.include_blind) if args.prepare else build_manifest()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
    print("已生成新副本，未自动确认真值。" if args.prepare else "已生成 1 个参考、10 个调试、120 个盲测任务。")
