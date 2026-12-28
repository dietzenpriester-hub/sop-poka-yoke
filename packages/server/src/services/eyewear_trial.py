"""眼镜工位 9821 旁路回放。输入为已登记录像、固定标定片和可选的独立现场证据。"""

import base64
import hashlib
import io
import json
import tempfile
from pathlib import Path
from typing import Literal

import cv2
import numpy as np
from PIL import Image
from pydantic import BaseModel, ConfigDict, Field

from src.core import protocol  # noqa: F401 — 与共享协议相同的本地 packages 路径
from src.services.storage_service import get_storage_service
from edge.src.engine.eyewear_ai112 import SOP, assess_steps, binding_template, reconcile_pair
from edge.src.engine.eyewear_cell import SideDetector, inspect_cycle
from edge.src.engine.eyewear_vision import crop, frames, get_templates, observe

PROFILE = Path(__file__).resolve().parents[2] / "eyewear_9821.json"
if not PROFILE.is_file():
    PROFILE = Path(__file__).resolve().parents[4] / "eval/eyewear_9821.json"

ENGINE = "ai112-op09-mp-v2"


class TrialConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False, str_strip_whitespace=True)
    source_id: str = Field(min_length=1, max_length=64)
    reference_id: str = Field(min_length=1, max_length=64)
    station: str = Field(min_length=1, max_length=128)
    revision: str = Field(min_length=1, max_length=60)
    order: Literal["either", "left_first", "right_first"] = "either"
    independent: bool = False
    regions: dict[Literal["anchor", "left", "right"], list[int]] = Field(default_factory=dict)
    min_correlation: float = Field(default=0.90, ge=0.8, le=1.0)
    max_mean_difference: float = Field(default=18.0, ge=0, le=30)


def fingerprint(obj: dict) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()).hexdigest()


def segmentation_warning(windows: list[dict]) -> str | None:
    # 托盘因机位偏移被反复检出时，不把中间空段解释为独立产品。
    suspect = [w["id"] for w in windows if len(w["patch"]) != 2 or any(
        e["start"] < w["start"] or e["end"] >= w["end"] for e in w["patch"] + w["scanner"]
    )]
    if suspect:
        return f"{'、'.join(suspect)} 夹料数量或动作边界异常，请复核机位、遮挡和分件；候选段数不等于产量"
    return None


def _image(data: bytes, size: list[int]) -> np.ndarray:
    try:
        with Image.open(io.BytesIO(data), formats=["PNG", "JPEG"]) as im:
            if list(im.size) != size:
                raise ValueError(f"标准图须为 {size[0]} × {size[1]}，请勿缩放或旋转")
            return np.asarray(im.convert("L"))
    except (OSError, Image.DecompressionBombError) as exc:
        raise ValueError("标准图不是有效的 PNG 或 JPEG") from exc


def _fetch(path: str, target: Path) -> str:
    bucket, _, key = path.partition("/")
    if bucket != "sop-learning" or not key or not key.endswith(".mp4"):
        raise ValueError("只能读取已登记的学习录像")
    get_storage_service().client.fget_object(bucket, key, str(target))
    with target.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _thumbnail(image: np.ndarray, box: list[int]) -> str:
    x, y, right, bottom = box
    pad = 65
    tile = crop(image, [max(0, x - pad), max(0, y - pad), right + pad, bottom + pad])
    scale = min(1, 360 / max(tile.shape[:2]))
    tile = cv2.resize(tile, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    ok, jpg = cv2.imencode(".jpg", tile, [cv2.IMWRITE_JPEG_QUALITY, 82])
    if not ok:
        raise ValueError("无法生成局部证据")
    return base64.b64encode(jpg).decode("ascii")


def _evidence(video: Path, profile: dict, cycles: list[dict], regions: dict) -> None:
    """回读峰值、双侧同帧及工序间隔的抽样；区间抽样不代表已识别出排扣或撕膜。"""
    targets: dict[int, list] = {}
    fps = profile["fps"]
    final_box = [140, 900, 965, 1430]
    if regions:
        coords = list(zip(*regions.values()))
        final_box = [min(coords[0]), min(coords[1]), max(coords[2]), max(coords[3])]
    for cycle in cycles:
        cycle["images"] = []
        for key in ("patch", "scanner", "tray"):
            events = [cycle[key]] if key == "tray" and cycle[key] else cycle[key] or []
            for event in events:
                idx = round(event["peak_sec"] * fps)
                targets.setdefault(idx, []).append((cycle, key, event["box"]))
        visible = cycle["visible_at"]
        if visible is not None:
            for delta in (0.2, 0.1, 0):
                targets.setdefault(round((visible - delta) * fps), []).append((cycle, "tape", final_box))
        # 不把时间位置直接标成工序完成。给人工复查保留前道及贴后至读码之间的局部图。
        stop = cycle["receipt"].get("sec", cycle["scanner"][0]["start"] if cycle["scanner"] else cycle["end"])
        start = max((p["end"] for p in cycle["patch"]), default=cycle["start"])
        times = [cycle["start"] + 0.5, *(start + (stop - start) * n / 5 for n in range(1, 5))]
        for sec in times:
            idx = round(sec * fps / profile["sample_every"]) * profile["sample_every"]
            if cycle["start"] <= idx / fps < min(stop, cycle["end"]) and idx not in targets:
                targets[idx] = [(cycle, "sample", [460, 860, 1050, 1360])]
    for idx, frame, _ in frames(video, profile, profile["sample_every"]):
        for cycle, key, box in targets.pop(idx, []):
            cycle["images"].append({"kind": key, "sec": idx / fps, "jpeg": _thumbnail(frame, box)})
        if not targets:
            break
    if targets:
        raise ValueError("证据帧不完整，请检查录像")


def run_trial(
    config: TrialConfig, paths: dict[str, str], samples: dict[str, bytes],
    orders: dict | None, capture: dict | None,
) -> dict:
    profile = json.loads(PROFILE.read_bytes())
    options = config.model_dump()
    detector = None
    standard_hash = None
    if samples or config.regions:
        if set(config.regions) != {"anchor", "left", "right"}:
            raise ValueError("请框选定位特征、产品左侧、产品右侧三个独立区域")
        images = {key: _image(data, profile["frame_size"]) for key, data in samples.items()}
        detector = SideDetector(options, images)
        standard_hash = fingerprint({
            "images": {key: hashlib.sha256(data).hexdigest() for key, data in samples.items()},
            "revision": config.revision, "regions": config.regions,
            "min_correlation": config.min_correlation, "max_mean_difference": config.max_mean_difference,
        })
    if (orders is None) != (capture is None):
        raise ValueError("工单绑定和设备回执必须一起提供")
    if orders is not None and orders.get("station_id") != config.station:
        raise ValueError("工单与验证工位不一致")
    with tempfile.TemporaryDirectory(prefix="sop-cell-") as work:
        ref, source = Path(work) / "ref.mp4", Path(work) / "source.mp4"
        reference_hash = _fetch(paths[config.reference_id], ref)
        if reference_hash != profile["reference_sha256"]:
            raise ValueError("标定片指纹不符，请选择 IMG_9821 的 30 fps 预览片作为标定来源")
        if config.reference_id == config.source_id:
            source, source_hash = ref, reference_hash
        else:
            source_hash = _fetch(paths[config.source_id], source)
        observations = []
        signatures = {}
        # 标定片的另一次转码不能算新样本。多时点缩略图只用于排除同源，不证明独立。
        for i, frame, total in frames(ref, profile, 300):
            signatures[i] = cv2.resize(frame, (48, 72), interpolation=cv2.INTER_AREA)
        ref_total = total
        differences = []
        frame_count = 0

        def on_frame(i: int, gray: np.ndarray, total: int) -> None:
            nonlocal frame_count
            if total > profile["fps"] * 300:
                raise ValueError("单次工位试验限制 5 分钟，请按完整产品周期拆分录像")
            frame_count += 1
            if i in signatures and abs(total - ref_total) <= 3:
                sample = cv2.resize(gray, (48, 72), interpolation=cv2.INTER_AREA)
                expected = cv2.cvtColor(signatures[i], cv2.COLOR_BGR2GRAY)
                differences.append(cv2.mean(cv2.absdiff(sample, expected))[0])
            if detector:
                observations.append({"sec": i / profile["fps"], **detector.classify(gray)})

        windows, duration = observe(source, profile, get_templates(ref, profile), on_frame=on_frame)
        if not windows or len(windows) > 32 or sum(len(w["patch"]) + len(w["scanner"]) for w in windows) > 100:
            raise ValueError("候选事件过多或无有效片段，请检查机位和标定")
        same = reference_hash == source_hash or bool(differences and np.mean(differences) < 8)
        identity = {
            "video_sha256": source_hash,
            "profile_sha256": fingerprint({"profile": profile, "engine": ENGINE, "order": config.order,
                                           "sop": SOP, "revision": config.revision}),
        }
        report = dict(identity, cycles=windows, mode="offline_shadow", sop=SOP, release_allowed=False)
        report.update(
            standard_sha256=standard_hash, same_as_reference=same, duration_sec=duration,
            sampled_frames=frame_count, sample_hz=profile["fps"] / profile["sample_every"],
            engine=ENGINE, config=options, duplicate_sample="double" in samples,
            orders_sha256=fingerprint(orders) if orders else None,
            receipts_sha256=fingerprint(capture) if capture else None,
        )
        cycles = report["cycles"]
        warning = segmentation_warning(cycles)
        if warning:
            report["segmentation_warning"] = warning
        try:
            reconcile_pair(report, orders, capture)
        except (KeyError, TypeError, AttributeError, OverflowError) as exc:
            raise ValueError("无效的工单或设备回执结构") from exc
        report["order_template"] = binding_template(report)
        for cycle in cycles:
            decision = inspect_cycle(
                cycle, observations, order=config.order, reference=same or not config.independent,
                has_duplicate="double" in samples,
            )
            cycle.update(decision)
            if warning:
                decision["pending"].append("本次回放存在可疑分段，须核对完整录像")
            cycle["automatic"] = {"pending": decision["pending"], "defects": decision["defects"]}
            assess_steps(cycle, {})
        report["tail_sec"] = round(duration - cycles[-1]["end"], 3)
        _evidence(source, profile, cycles, config.regions)
        return report
