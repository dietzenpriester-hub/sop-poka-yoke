"""独立现场盲测的离线入口。

工作流（按现有代码能直接跑通的最短路径）：

1. 读版本化 JSON 清单。优先使用清单里已经人工确认的指纹文件；
   没有该文件时，才按清单里钉死的参考窗和 ``sample_times_sec`` 取帧，
   再交给 ``build_visual_fingerprint``。来源路径、文件 SHA256 和指纹 SHA256 写入结果。
   抽帧按 100 毫秒目标槽取最近的真实源帧，保留源片时间戳，画面仍走
   ``_resize_max_dim``。只解码并保留当前时间窗，不把整段帧留在进程里。
2. 回放前拒绝分组重叠、参考/盲测 SHA256 重叠、重复案例、缺字段、缺文件、
   非法时间窗、空帧，以及案例和参考的 SOP 版本或步骤不一致。
   同一原片切出来的衍生文件必须沿用同一个原始录制分组，
   这一条由提供录像的人保证，脚本只负责核对并拒绝。
3. 通过检查后，把同一批帧、同一条时间戳、同一份指纹分别送给基线
   （``offline_candidate=None``）和显式离线候选 ``segment_start_anchor``。
   判定仍走 ``validate_sop_pipeline.replay`` 与 ``diagnose_reference_alignment.replay_verbose``。

示例清单和本地合成视频都不能生成现场通过结论。现场候选保持 shadow。
不读历史报警当真值，不写 ``eval/results``。

用法::

    packages/edge/.venv/bin/python scripts/eval_reference_blind.py \\
        --manifest eval/reference_blind_manifest.example.json --check
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import math
import statistics
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import cv2
import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
MANIFEST_VERSION = "reference_blind.v1"
REPLAY_FPS = 10.0
SLOT_SEC = 1.0 / REPLAY_FPS
# 运行引擎把 ``_started_at or observed_at`` 里的 0 当成缺值。
# 只在离线回放加同一个正偏移，判定后减回标注时间轴，不改引擎。
OFFLINE_TIME_ORIGIN_SHIFT = 1e-3
CANDIDATE_NAME = "segment_start_anchor"
RESULTS_DIR = REPO_ROOT / "eval" / "results"
HISTORICAL_PREFIXES = ("img_9821_", "alignment_anchor_ab_")
SCENE_TRUTH = {
    "normal_blocked": "correct",
    "missed_similar_end": "incorrect",
    "wrong_order": "incorrect",
    "wrong_action_similar_end": "incorrect",
    "normal_speed": "correct",
    "fast": "correct",
    "slow": "correct",
    "short_occlusion": "correct",
}
SCENE_LABELS = {
    "normal_blocked": "正常完成时被拦",
    "missed_similar_end": "终态相似的漏做",
    "wrong_order": "错序",
    "wrong_action_similar_end": "终态相似的错动作",
    "normal_speed": "正常速度",
    "fast": "偏快",
    "slow": "偏慢",
    "short_occlusion": "短遮挡",
}
TRUTH_LABELS = {"correct": "操作正确", "incorrect": "操作错误"}
TRUTH_INPUTS = {
    "correct": "correct",
    "操作正确": "correct",
    "incorrect": "incorrect",
    "操作错误": "incorrect",
}
HUMAN_SOURCES = {"human_annotation", "人工标注"}
ALARM_SOURCES = {"historical_alarm", "历史报警", "alarm", "报警判定"}
VERDICTS = {
    "correct_pass",
    "early_pass",
    "false_accept",
    "review",
    "undecided",
}


def _load_module(name: str, path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载模块: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


AB = _load_module(
    "ab_reference_alignment_blind", REPO_ROOT / "scripts" / "ab_reference_alignment.py"
)


def canonical_sha256(payload: Any) -> str:
    """与固定夹具脚本相同的指纹哈希口径。"""
    return AB.fingerprint_sha256(payload)


def file_sha256(path: Path) -> str:
    return AB.VALIDATE.sha256_of(path)


def normalize_rel(value: Any) -> str:
    """把清单里的原片引用收成相对路径，拒绝绝对路径和越界。"""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("路径为空")
    raw = value.strip().replace("\\", "/")
    path = Path(raw)
    if path.is_absolute() or raw.startswith("/"):
        raise ValueError(f"路径必须是相对路径: {value}")
    parts: list[str] = []
    for part in path.parts:
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                raise ValueError(f"路径越出清单目录: {value}")
            parts.pop()
            continue
        parts.append(part)
    if not parts:
        raise ValueError(f"路径为空: {value}")
    return "/".join(parts)


def resolve_under(manifest_dir: Path, relative: str) -> Path:
    root = manifest_dir.resolve()
    target = (root / relative).resolve()
    if target != root and root not in target.parents:
        raise ValueError(f"路径越出清单目录: {relative}")
    return target


def as_finite_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def fraction(count: int, total: int) -> dict[str, Any]:
    return {
        "count": count,
        "total": total,
        "rate": None if total == 0 else round(count / total, 4),
    }


def latency_block(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"samples": 0, "mean": None, "p95": None}
    return {
        "samples": len(values),
        "mean": round(statistics.fmean(values), 3),
        "p95": AB.VALIDATE.percentile(values, 0.95),
    }


def classify_observation(
    *,
    ground_truth: str,
    verified: bool,
    verified_at_sec: float | None,
    final_status: str,
    completion_sec: float | None,
) -> str:
    """只根据人工窗口里的通过时刻归类，不把未判定改写成拒绝。"""
    if verified:
        if ground_truth == "incorrect":
            return "false_accept"
        if verified_at_sec is None or completion_sec is None:
            return "undecided"
        if verified_at_sec + 1e-6 < completion_sec:
            return "early_pass"
        return "correct_pass"
    if final_status == "review":
        return "review"
    return "undecided"


def observation_reason(verdict: str, engine_reason: str) -> str | None:
    if verdict == "correct_pass":
        return None
    if verdict == "early_pass":
        return "在人工确认的完成时刻之前已通过"
    if verdict == "false_accept":
        return "错误操作被判定通过"
    if verdict == "review":
        return engine_reason or "review"
    return engine_reason or "window_ended_undecided"


def samples_sha256(samples: list[tuple[float, np.ndarray]]) -> str:
    digest = hashlib.sha256()
    for timestamp, frame in samples:
        array = np.ascontiguousarray(frame)
        digest.update(f"{timestamp:.6f}|{array.shape}|".encode())
        digest.update(array.tobytes())
    return digest.hexdigest()


def _string_list(value: Any, label: str, errors: list[str]) -> list[str]:
    if not isinstance(value, list) or not value:
        errors.append(f"缺失字段：{label}")
        return []
    groups: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            errors.append(f"缺失字段：{label}")
            continue
        groups.append(item.strip())
    return groups


def _require_text(
    entry: dict[str, Any], key: str, errors: list[str], label: str
) -> str:
    value = entry.get(key)
    if not isinstance(value, str) or not value.strip():
        errors.append(f"缺失字段：{label}")
        return ""
    return value.strip()


def _truth_of(value: Any, errors: list[str]) -> str:
    if not isinstance(value, str):
        errors.append("缺失字段：真值")
        return ""
    truth = TRUTH_INPUTS.get(value.strip())
    if truth is None:
        errors.append("真值只能是操作正确或操作错误")
        return ""
    return truth


def _source_of(value: Any, *, ready: bool, errors: list[str]) -> str:
    if not isinstance(value, str) or not value.strip():
        if ready:
            errors.append("缺失字段：真值来源")
        return ""
    token = value.strip()
    if token in ALARM_SOURCES:
        errors.append("禁止把历史报警判定当作真值")
        return ""
    if ready and token not in HUMAN_SOURCES:
        errors.append("真值来源必须是人工标注")
        return ""
    return token


def _window_of(entry: dict[str, Any], errors: list[str]) -> tuple[float, float] | None:
    window = entry.get("window")
    if not isinstance(window, dict):
        errors.append("缺失字段：时间窗")
        return None
    start = as_finite_number(window.get("start_sec"))
    end = as_finite_number(window.get("end_sec"))
    if start is None or end is None:
        errors.append("时间窗不是有限区间")
        return None
    if start < 0:
        errors.append("时间窗超出视频")
        return None
    if end <= start:
        errors.append("时间窗起止反了")
        return None
    return start, end


def _completion_of(
    entry: dict[str, Any],
    truth: str,
    window: tuple[float, float] | None,
    *,
    ready: bool,
    errors: list[str],
) -> float | None:
    present = "completion_sec" in entry and entry.get("completion_sec") is not None
    if truth == "incorrect":
        if present:
            errors.append("错误操作不能填写正确完成时刻")
        return None
    if not present:
        if ready:
            errors.append("缺失字段：正确动作的实际完成时刻")
        return None
    completion = as_finite_number(entry.get("completion_sec"))
    if completion is None:
        errors.append("正确动作的完成时刻不是有限数")
        return None
    if window is not None and not (window[0] <= completion <= window[1]):
        errors.append("正确动作的完成时刻不在标注窗口内")
    return completion


def _rel_pair(entry: dict[str, Any], errors: list[str]) -> tuple[str, str]:
    try:
        source_path = normalize_rel(entry.get("source_path"))
    except ValueError as exc:
        errors.append(str(exc))
        source_path = ""
    try:
        clip_path = normalize_rel(entry.get("clip_path"))
    except ValueError as exc:
        errors.append(str(exc))
        clip_path = ""
    return source_path, clip_path


def _hex_sha(value: Any, label: str, errors: list[str]) -> str:
    if not isinstance(value, str) or not value.strip():
        errors.append(f"缺失字段：{label}")
        return ""
    token = value.strip().lower()
    if len(token) != 64 or any(char not in "0123456789abcdef" for char in token):
        errors.append(f"哈希格式不对：{label}")
        return ""
    return token


def _step_index(entry: dict[str, Any], errors: list[str]) -> int | None:
    value = entry.get("sop_step_index")
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        errors.append("缺失字段：SOP 步骤序号")
        return None
    return value


def _scene_of(entry: dict[str, Any], errors: list[str]) -> str:
    scene = entry.get("scene")
    if not isinstance(scene, str) or scene not in SCENE_TRUTH:
        errors.append("缺失字段：场景分类")
        return ""
    return scene


def explain_example(payload: dict[str, Any]) -> list[str]:
    references = (
        payload.get("references") if isinstance(payload.get("references"), list) else []
    )
    cases = payload.get("cases") if isinstance(payload.get("cases"), list) else []
    reasons = [
        "这是示例或待填清单，不是现场证据。",
        "未执行对齐回放，不能生成现场通过结论，也没有现场通过率。",
        "现场候选保持 shadow。",
        "禁止把历史报警判定或 eval/results 里的旧结果写成真值。",
    ]
    if not cases:
        reasons.append("无现场案例。")
    else:
        pending = []
        for case in cases:
            if not isinstance(case, dict):
                continue
            bits = [str(case.get("case_id") or "未命名案例")]
            if (
                case.get("evidence") == "example_placeholder"
                or case.get("human_confirmed") is not True
            ):
                bits.append("未经人工确认")
            if not case.get("clip_sha256") or not case.get("source_sha256"):
                bits.append("没有原片或切片哈希")
            if case.get("ground_truth_source") in (None, "", "placeholder"):
                bits.append("真值来源仍是占位")
            truth = TRUTH_INPUTS.get(str(case.get("ground_truth") or "").strip())
            if truth == "correct" and case.get("completion_sec") is None:
                bits.append("还没有填写实际完成时刻")
            pending.append("、".join(bits))
        reasons.append("待填条目：" + "；".join(pending))
    if not references:
        reasons.append("没有可冻结的参考步骤。")
    else:
        reasons.append(
            "参考指纹仍是占位。有已确认指纹时把 fingerprint.mode 设为 provided；"
            "没有指纹时改为 fixed_segment，并保留人工采样时刻。"
            "脚本不会把这些占位路径当成现场素材。"
        )
    return reasons


def _hash_roles(records: list[dict[str, str]]) -> list[str]:
    errors: list[str] = []
    owners: dict[str, list[dict[str, str]]] = {}
    for record in records:
        owners.setdefault(record["sha256"], []).append(record)
    for digest, group in owners.items():
        roles = {item["role"] for item in group}
        isolated = [item for item in group if item["role"] in {"reference", "tuning"}]
        blind = [item for item in group if item["role"] == "blind"]
        if isolated and blind:
            left = isolated[0]["relpath"]
            right = blind[0]["relpath"]
            errors.append(
                f"参考/盲测文件 SHA256 重叠：{digest} 同时属于 {left} 与 {right}（含改名拷贝）"
            )
        groups = {item["recording_group"] for item in group}
        if len(groups) > 1 and not (isolated and blind):
            shown = "、".join(sorted(groups))
            errors.append(
                f"同一文件内容进入了不同原始录制分组：{digest}（{shown}）。"
                "同一原片切分或改名后的衍生文件必须沿用同一个原始录制分组，这是数据提供方的责任"
            )
        if (
            roles == {"reference", "tuning"}
            and len({item["recording_group"] for item in group}) > 1
        ):
            errors.append(
                f"同一文件内容跨了参考分组和调参分组：{digest}。请按原片重新归组，这是数据提供方的责任"
            )
    return errors


def _source_group_errors(entries: list[dict[str, str]]) -> list[str]:
    errors: list[str] = []
    by_source: dict[str, str] = {}
    by_declared_hash: dict[str, str] = {}
    for entry in entries:
        source = entry.get("source_path") or ""
        group = entry.get("recording_group") or ""
        if source:
            previous = by_source.get(source)
            if previous is None:
                by_source[source] = group
            elif previous != group:
                errors.append(
                    f"同一原片的衍生文件使用了不同分组：{source}。"
                    "同一原片切分后的衍生文件必须沿用同一个原始录制分组，这是数据提供方的责任"
                )
        declared = entry.get("source_sha256") or ""
        if declared:
            previous_hash = by_declared_hash.get(declared)
            if previous_hash is None:
                by_declared_hash[declared] = group
            elif previous_hash != group:
                errors.append(
                    f"同一原片哈希使用了不同分组：{declared}。"
                    "同一原片切分后的衍生文件必须沿用同一个原始录制分组，这是数据提供方的责任"
                )
    return errors


def _group_overlap(payload_groups: dict[str, set[str]]) -> list[str]:
    errors: list[str] = []
    isolated = payload_groups["reference"] | payload_groups["tuning"]
    overlap = isolated & payload_groups["blind"]
    for group in sorted(overlap):
        errors.append(f"原始录制分组重叠：{group} 同时出现在隔离素材和盲测案例")
    return errors


def source_rate_problem(fps: float) -> str | None:
    """源帧率不够或无效时直接说明，不把素材说成已经按 10 Hz 采过。"""
    if isinstance(fps, bool) or not isinstance(fps, (int, float)):
        return "源帧率缺失或无效，不能按 10 Hz 取样"
    if not math.isfinite(fps) or fps <= 0:
        return "源帧率缺失或无效，不能按 10 Hz 取样"
    if fps + 1e-3 < REPLAY_FPS:
        return f"源帧率 {fps:.3f} Hz 低于 10 Hz，不能按 10 Hz 取样"
    return None


def slot_targets(start: float, end: float) -> list[float]:
    """窗口内每个 100 毫秒一个目标槽，右端点不另补一帧。"""
    if not math.isfinite(start) or not math.isfinite(end) or end <= start:
        return []
    count = int(math.floor((end - start - 1e-12) / SLOT_SEC)) + 1
    if count < 1:
        return []
    return [start + index * SLOT_SEC for index in range(count)]


def select_replay_indices(
    fps: float, frame_count: int, start: float, end: float
) -> list[int] | str:
    """每个目标槽取窗口内最近的真实帧。距离相同取更早的一帧，不重复补帧。"""
    problem = source_rate_problem(fps)
    if problem:
        return problem
    if frame_count <= 0:
        return "时间窗内没有有效帧"
    targets = slot_targets(start, end)
    if not targets:
        return "时间窗内没有有效帧"
    timestamps = [index / fps for index in range(frame_count)]
    eligible = [
        index
        for index, timestamp in enumerate(timestamps)
        if start - 1e-9 <= timestamp <= end + 1e-9
    ]
    if not eligible:
        return "时间窗内没有有效帧"
    chosen: list[int] = []
    used: set[int] = set()
    for slot in targets:
        lo = 0
        hi = len(eligible)
        while lo < hi:
            mid = (lo + hi) // 2
            if timestamps[eligible[mid]] < slot:
                lo = mid + 1
            else:
                hi = mid
        nearest: int | None = None
        nearest_distance: float | None = None
        for neighbor in (lo - 1, lo):
            if neighbor < 0 or neighbor >= len(eligible):
                continue
            index = eligible[neighbor]
            distance = abs(timestamps[index] - slot)
            if (
                nearest_distance is None
                or distance < nearest_distance - 1e-12
                or (
                    abs(distance - nearest_distance) <= 1e-12
                    and (nearest is None or index < nearest)
                )
            ):
                nearest = index
                nearest_distance = distance
        if nearest is None or nearest in used:
            continue
        used.add(nearest)
        chosen.append(nearest)
    if not chosen:
        return "时间窗内没有有效帧"
    return chosen


def probe_source(path: Path) -> tuple[float, int, float] | str:
    capture = cv2.VideoCapture(str(path))
    if not capture.isOpened():
        return f"无法打开素材：{path.name}"
    raw_fps = float(capture.get(cv2.CAP_PROP_FPS) or 0.0)
    raw_count = float(capture.get(cv2.CAP_PROP_FRAME_COUNT) or 0.0)
    capture.release()
    problem = source_rate_problem(raw_fps)
    if problem:
        return problem
    if not math.isfinite(raw_count) or raw_count <= 0:
        return "素材没有有效帧"
    count = int(round(raw_count))
    return raw_fps, count, count / raw_fps


def load_selected_frames(
    path: Path, fps: float, indices: list[int]
) -> list[tuple[float, np.ndarray]] | str:
    """顺序解码，只保留选中的帧，读到最后一帧就停。"""
    if not indices:
        return "时间窗内没有有效帧"
    wanted = set(indices)
    found: dict[int, np.ndarray] = {}
    capture = cv2.VideoCapture(str(path))
    if not capture.isOpened():
        return f"无法打开素材：{path.name}"
    index = 0
    try:
        while len(found) < len(wanted):
            ok, frame = capture.read()
            if not ok:
                break
            if index in wanted:
                found[index] = AB.VALIDATE.frame_extractor._resize_max_dim(
                    frame, AB.VALIDATE.REPLAY_MAX_DIM
                )
            index += 1
    finally:
        capture.release()
    if len(found) != len(wanted):
        return "时间窗内没有足够的有效帧"
    return [(index / fps, found[index]) for index in indices]


def sample_replay_frames(
    path: Path, replay_fps: float = REPLAY_FPS
) -> list[tuple[float, np.ndarray]]:
    """整段按 100 毫秒目标槽取样。测试和短片使用；正式回放只取时间窗。"""
    if isinstance(replay_fps, bool) or not isinstance(replay_fps, (int, float)):
        raise ValueError("采样率固定为 10 Hz")
    if (
        not math.isfinite(float(replay_fps))
        or abs(float(replay_fps) - REPLAY_FPS) > 1e-9
    ):
        raise ValueError("采样率固定为 10 Hz")
    probed = probe_source(path)
    if isinstance(probed, str):
        raise ValueError(probed)
    fps, count, duration = probed
    indices = select_replay_indices(fps, count, 0.0, duration)
    if isinstance(indices, str):
        raise ValueError(indices)
    loaded = load_selected_frames(path, fps, indices)
    if isinstance(loaded, str):
        raise ValueError(loaded)
    return loaded


class MediaLibrary:
    """只记住帧率和帧数。像素只在当前案例的时间窗里短暂存在。"""

    def __init__(self) -> None:
        self._meta: dict[Path, tuple[float, int, float] | str] = {}
        self.retained_frames = 0

    def probe(self, path: Path) -> tuple[float, int, float] | str:
        cached = self._meta.get(path)
        if cached is not None:
            return cached
        probed = probe_source(path)
        self._meta[path] = probed
        return probed

    def open_error(self, path: Path) -> str | None:
        probed = self.probe(path)
        return probed if isinstance(probed, str) else None

    def load_window(
        self, path: Path, start: float, end: float
    ) -> list[tuple[float, np.ndarray]] | str:
        probed = self.probe(path)
        if isinstance(probed, str):
            return probed
        fps, count, _duration = probed
        issue = window_sample_issue(fps, count, _duration, start, end)
        if issue:
            return issue
        indices = select_replay_indices(fps, count, start, end)
        if isinstance(indices, str):
            return indices
        return load_selected_frames(path, fps, indices)


def window_sample_issue(
    fps: float, frame_count: int, duration: float, start: float, end: float
) -> str | None:
    tolerance = 0.5 / REPLAY_FPS
    if end > duration + tolerance:
        return "时间窗超出视频"
    selected = select_replay_indices(fps, frame_count, start, end)
    if isinstance(selected, str):
        return selected
    if len(selected) < 2:
        return "时间窗内没有足够的有效帧"
    return None


def _pick_reference_frames(
    frames: list[tuple[float, np.ndarray]],
    sample_times: list[float],
) -> tuple[list[tuple[float, np.ndarray]], str | None]:
    if len(frames) < 2:
        return [], "参考分段没有有效帧"
    tolerance = 0.5 / REPLAY_FPS + 1e-6
    chosen: list[tuple[float, np.ndarray]] = []
    used: set[int] = set()
    for sample_time in sample_times:
        index = min(
            range(len(frames)), key=lambda item: abs(frames[item][0] - sample_time)
        )
        if abs(frames[index][0] - sample_time) > tolerance:
            return [], f"参考采样时刻 {sample_time} 附近没有帧"
        if index in used:
            return [], "参考采样时刻落到了同一帧"
        used.add(index)
        chosen.append(frames[index])
    if len(chosen) < 2:
        return [], "参考分段没有足够的有效帧"
    return chosen, None


def _sample_times(
    entry: dict[str, Any], window: tuple[float, float] | None, errors: list[str]
) -> list[float]:
    raw = entry.get("sample_times_sec")
    if not isinstance(raw, list) or len(raw) < 2:
        errors.append("缺失字段：参考帧采样时刻")
        return []
    times: list[float] = []
    for item in raw:
        number = as_finite_number(item)
        if number is None:
            errors.append("参考帧采样时刻不是有限数")
            return []
        times.append(number)
    if times != sorted(times):
        errors.append("参考帧采样时刻必须按时间升序")
        return []
    if window is not None and any(
        not (window[0] <= item <= window[1]) for item in times
    ):
        errors.append("参考帧采样时刻超出参考分段")
    return times


def _fingerprint_spec(entry: dict[str, Any], errors: list[str]) -> dict[str, Any]:
    spec = entry.get("fingerprint")
    if not isinstance(spec, dict):
        errors.append("缺失字段：参考指纹")
        return {}
    mode = spec.get("mode")
    if mode not in {"provided", "fixed_segment"}:
        errors.append("参考指纹模式只能是 provided 或 fixed_segment")
        return {}
    return spec


def _bind_file(
    *,
    manifest_dir: Path,
    relative: str,
    declared: str,
    role: str,
    recording_group: str,
    errors: list[str],
    records: list[dict[str, str]],
) -> Path | None:
    if not relative:
        return None
    try:
        path = resolve_under(manifest_dir, relative)
    except ValueError as exc:
        errors.append(str(exc))
        return None
    if not path.is_file():
        errors.append(f"缺失素材：{relative}")
        return None
    digest = file_sha256(path)
    if declared and digest != declared:
        errors.append(f"文件哈希与清单不一致：{relative}")
    records.append(
        {
            "role": role,
            "recording_group": recording_group,
            "relpath": relative,
            "sha256": digest,
        }
    )
    return path


def _check_ready_entry_files(
    entry: dict[str, Any],
    *,
    role: str,
    manifest_dir: Path,
    library: MediaLibrary,
    errors: list[str],
    records: list[dict[str, str]],
    need_window: bool = True,
) -> dict[str, Any] | None:
    source_rel, clip_rel = _rel_pair(entry, errors)
    source_sha = _hex_sha(entry.get("source_sha256"), "原片 SHA256", errors)
    clip_sha = _hex_sha(entry.get("clip_sha256"), "切片 SHA256", errors)
    window = _window_of(entry, errors) if need_window else None
    source_path = _bind_file(
        manifest_dir=manifest_dir,
        relative=source_rel,
        declared=source_sha,
        role=role,
        recording_group=str(entry.get("recording_group") or ""),
        errors=errors,
        records=records,
    )
    clip_path = source_path
    if clip_rel and clip_rel != source_rel:
        clip_path = _bind_file(
            manifest_dir=manifest_dir,
            relative=clip_rel,
            declared=clip_sha,
            role=role,
            recording_group=str(entry.get("recording_group") or ""),
            errors=errors,
            records=records,
        )
    elif (
        clip_rel == source_rel
        and source_path is not None
        and clip_sha
        and source_sha
        and clip_sha != source_sha
    ):
        errors.append(f"文件哈希与清单不一致：{clip_rel}")
    if not need_window:
        if clip_path is None:
            return None
        return {
            "source_path": source_rel,
            "source_sha256": source_sha,
            "clip_path": clip_rel,
            "clip_sha256": file_sha256(clip_path),
        }
    if clip_path is None or window is None:
        return None
    probed = library.probe(clip_path)
    if isinstance(probed, str):
        errors.append(
            probed if probed.startswith("无法打开") else f"{clip_rel}：{probed}"
        )
        return None
    fps, count, duration = probed
    media_error = window_sample_issue(fps, count, duration, window[0], window[1])
    if media_error:
        errors.append(f"{clip_rel}：{media_error}")
        return None
    return {
        "source_path": source_rel,
        "source_sha256": source_sha,
        "clip_path": clip_rel,
        "clip_sha256": file_sha256(clip_path),
        "clip_file": clip_path,
        "window": {"start_sec": window[0], "end_sec": window[1]},
        "duration_sec": round(duration, 6),
    }


def _load_provided_fingerprint(
    spec: dict[str, Any], manifest_dir: Path, errors: list[str]
) -> dict[str, Any] | None:
    raw_path = spec.get("path")
    try:
        relative = normalize_rel(raw_path)
    except ValueError as exc:
        errors.append(
            str(exc) if isinstance(raw_path, str) else "缺失字段：已确认指纹路径"
        )
        return None
    try:
        path = resolve_under(manifest_dir, relative)
    except ValueError as exc:
        errors.append(str(exc))
        return None
    if not path.is_file():
        errors.append(f"缺失素材：{relative}")
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        errors.append(f"指纹文件不是 JSON：{relative}")
        return None
    fingerprint = (
        payload.get("fingerprint")
        if isinstance(payload, dict) and "fingerprint" in payload
        else payload
    )
    if not isinstance(fingerprint, dict):
        errors.append(f"指纹文件不可用：{relative}")
        return None
    problem = AB.VALIDATE.reference_alignment._validate_fingerprint(fingerprint)
    if problem:
        errors.append(f"指纹不可用：{problem}")
        return None
    actual = canonical_sha256(fingerprint)
    declared = spec.get("sha256")
    if not isinstance(declared, str) or not declared.strip():
        errors.append("缺失字段：已确认指纹 SHA256")
    elif declared.strip().lower() != actual:
        errors.append(f"指纹哈希与清单不一致：{relative}")
    return {
        "mode": "provided",
        "fingerprint": fingerprint,
        "fingerprint_path": relative,
        "fingerprint_file_sha256": file_sha256(path),
        "fingerprint_sha256": actual,
        "sample_times_sec": None,
        "sample_frame_timestamps": None,
    }


def _build_fixed_fingerprint(
    spec_times: list[float],
    media: dict[str, Any],
    library: MediaLibrary,
    errors: list[str],
) -> dict[str, Any] | None:
    loaded = library.load_window(
        media["clip_file"],
        float(media["window"]["start_sec"]),
        float(media["window"]["end_sec"]),
    )
    if isinstance(loaded, str):
        errors.append(loaded)
        return None
    samples, problem = _pick_reference_frames(loaded, spec_times)
    if problem or not samples:
        errors.append(problem or "参考分段没有有效帧")
        return None
    duration = float(media["window"]["end_sec"]) - float(media["window"]["start_sec"])
    fingerprint = AB.VALIDATE.visual_fingerprint.build_visual_fingerprint(
        [frame for _, frame in samples],
        duration_sec=duration,
    )
    if not fingerprint:
        errors.append("参考分段没有生成视觉指纹")
        return None
    problem = AB.VALIDATE.reference_alignment._validate_fingerprint(fingerprint)
    if problem:
        errors.append(f"指纹不可用：{problem}")
        return None
    frozen = json.loads(json.dumps(fingerprint))
    return {
        "mode": "fixed_segment",
        "fingerprint": frozen,
        "fingerprint_path": None,
        "fingerprint_file_sha256": None,
        "fingerprint_sha256": canonical_sha256(frozen),
        "sample_times_sec": spec_times,
        "sample_frame_timestamps": [round(timestamp, 6) for timestamp, _ in samples],
    }


def _public_fingerprint(
    reference: dict[str, Any], built: dict[str, Any]
) -> dict[str, Any]:
    fingerprint = built["fingerprint"]
    return {
        "reference_id": reference["reference_id"],
        "mode": built["mode"],
        "sop_version": reference["sop_version"],
        "sop_step_id": reference["sop_step_id"],
        "sop_step_index": reference["sop_step_index"],
        "recording_group": reference["recording_group"],
        "station_id": reference["station_id"],
        "camera_id": reference["camera_id"],
        "source_path": reference["source_path"],
        "source_sha256": reference["source_sha256"],
        "clip_path": reference["clip_path"],
        "clip_sha256": reference["clip_sha256"],
        "window": reference["window"],
        "sample_times_sec": built["sample_times_sec"],
        "sample_frame_timestamps": built["sample_frame_timestamps"],
        "fingerprint_path": built["fingerprint_path"],
        "fingerprint_file_sha256": built["fingerprint_file_sha256"],
        "fingerprint_sha256": built["fingerprint_sha256"],
        "fingerprint_version": fingerprint.get("version"),
        "fingerprint_extractor": fingerprint.get("extractor"),
        "thresholds": fingerprint.get("thresholds"),
    }


def _shift_samples(
    samples: list[tuple[float, np.ndarray]],
) -> list[tuple[float, np.ndarray]]:
    shift = OFFLINE_TIME_ORIGIN_SHIFT
    return [(timestamp + shift, frame) for timestamp, frame in samples]


def _restore_time(timestamp: float | None) -> float | None:
    if timestamp is None:
        return None
    return timestamp - OFFLINE_TIME_ORIGIN_SHIFT


def run_arm(
    fingerprint: dict[str, Any],
    samples: list[tuple[float, np.ndarray]],
    *,
    ground_truth: str,
    completion_sec: float | None,
    offline_candidate: str | None,
) -> dict[str, Any]:
    """同一函数、同一帧列。候选只通过 offline_candidate 显式打开。

    两条臂使用同一个正时间偏移，避免源片时间 0 被引擎当成缺值。
    提前通过和确认时延都改回原始标注时间轴。
    """
    shifted = _shift_samples(samples)
    outcome = AB.VALIDATE.replay(
        fingerprint,
        shifted,
        trace_blockers=True,
        offline_candidate=offline_candidate,
    )
    diagnosis = None
    if not outcome.verified:
        diagnosis = AB.DIAGNOSE.replay_verbose(
            fingerprint,
            shifted,
            offline_candidate=offline_candidate,
        )
    verified_at = _restore_time(outcome.verified_at_sec)
    verdict = classify_observation(
        ground_truth=ground_truth,
        verified=bool(outcome.verified),
        verified_at_sec=verified_at,
        final_status=outcome.final_status,
        completion_sec=completion_sec,
    )
    confirm_latency = None
    early_by = None
    if (
        verdict == "correct_pass"
        and verified_at is not None
        and completion_sec is not None
    ):
        confirm_latency = round(verified_at - completion_sec, 3)
    if (
        verdict == "early_pass"
        and verified_at is not None
        and completion_sec is not None
    ):
        early_by = round(completion_sec - verified_at, 3)
    blocked = None if diagnosis is None else diagnosis.get("blocked_checks")
    return {
        "verdict": verdict,
        "reason": observation_reason(verdict, outcome.final_reason),
        "engine_status": outcome.final_status,
        "engine_reason": outcome.final_reason,
        "advanced": bool(outcome.reached_milestone > 0 or outcome.verified),
        "reached_milestone": int(outcome.reached_milestone),
        "milestone_count": int(outcome.milestone_count),
        "verified": bool(outcome.verified),
        "verified_at_sec": None
        if verified_at is None
        else round(float(verified_at), 6),
        "confirm_latency_sec": confirm_latency,
        "early_by_sec": early_by,
        "rejection_latency_sec": None,
        "blocked_checks": blocked,
        "offline_candidate": offline_candidate,
    }


def summarize_version(cases: list[dict[str, Any]], version: str) -> dict[str, Any]:
    positives = [case for case in cases if case["ground_truth"] == "correct"]
    negatives = [case for case in cases if case["ground_truth"] == "incorrect"]
    rows = [case[version] for case in cases]
    positive_rows = [case[version] for case in positives]
    negative_rows = [case[version] for case in negatives]

    def count(items: list[dict[str, Any]], verdict: str) -> int:
        return sum(1 for item in items if item["verdict"] == verdict)

    confirm = [
        item["confirm_latency_sec"]
        for item in positive_rows
        if item["verdict"] == "correct_pass" and item["confirm_latency_sec"] is not None
    ]
    return {
        "positive_total": len(positives),
        "negative_total": len(negatives),
        "correct_pass": fraction(count(positive_rows, "correct_pass"), len(positives)),
        "early_pass": fraction(count(positive_rows, "early_pass"), len(positives)),
        "false_accept": fraction(count(negative_rows, "false_accept"), len(negatives)),
        "review_positive": fraction(count(positive_rows, "review"), len(positives)),
        "review_negative": fraction(count(negative_rows, "review"), len(negatives)),
        "undecided_positive": fraction(
            count(positive_rows, "undecided"), len(positives)
        ),
        "undecided_negative": fraction(
            count(negative_rows, "undecided"), len(negatives)
        ),
        "confirm_latency_sec": latency_block(confirm),
        "rejection_latency_sec": None,
        "rejection_latency_note": "窗口结束未判定和待复核都不计入拒绝时延",
        "case_count": len(rows),
    }


def compare_cases(cases: list[dict[str, Any]]) -> dict[str, list[str]]:
    new_false: list[str] = []
    new_early: list[str] = []
    reduced: list[str] = []
    for case in cases:
        baseline = case["baseline"]["verdict"]
        candidate = case["candidate"]["verdict"]
        if candidate == "false_accept" and baseline != "false_accept":
            new_false.append(case["case_id"])
            case["new_false_accept"] = True
        else:
            case["new_false_accept"] = False
        if candidate == "early_pass" and baseline != "early_pass":
            new_early.append(case["case_id"])
            case["new_early_pass"] = True
        else:
            case["new_early_pass"] = False
        blocked = baseline in {"undecided", "review"}
        if (
            case["ground_truth"] == "correct"
            and blocked
            and candidate == "correct_pass"
        ):
            reduced.append(case["case_id"])
            case["false_reject_reduced"] = True
        else:
            case["false_reject_reduced"] = False
    return {
        "new_false_accept_cases": new_false,
        "new_early_pass_cases": new_early,
        "false_reject_reduced_cases": reduced,
    }


def _empty_comparison() -> dict[str, Any]:
    return {
        "available": False,
        "field_pass_rate": None,
        "new_false_accept_cases": [],
        "new_early_pass_cases": [],
        "false_reject_reduced_cases": [],
        "rejection_latency_sec": None,
    }


def _limitations(evidence_domain: str, replayed: bool) -> list[str]:
    notes = [
        "本入口只做本地离线文件回放，不连接 MQTT、MES、PLC 或生产数据库。",
        "历史报警和 eval/results 里的旧 JSON 不是真值。",
        "提前通过单独列出，不计入正确通过。",
        "窗口结束未判定不是实际拒绝，其窗口长度不是拒绝时延。",
        "确认时延只统计正确通过，等于通过时刻减去人工完成时刻。",
        "现场候选保持 shadow。本入口不下达现场验收结论，field_pass_rate 固定为空。",
    ]
    if evidence_domain != "independent_field" or not replayed:
        notes.append(
            "当前没有经确认的独立现场录像进入回放，不能给出现场结论或现场通过率。"
        )
    elif replayed:
        notes.append("下列分子和分母只供复核，不是现场验收通过率。")
    if evidence_domain == "local_synthetic":
        notes.append("本次样本是本地合成视频或帧，不是现场验收。")
    return notes


def _base_report(
    *,
    status: str,
    evidence_domain: str,
    replay_executed: bool,
    reasons: list[str],
    errors: list[str],
    manifest_label: str,
    manifest_file_sha256: str,
    conclusion: str,
) -> dict[str, Any]:
    return {
        "manifest_version": MANIFEST_VERSION,
        "manifest_path": manifest_label,
        "manifest_file_sha256": manifest_file_sha256 or None,
        "replay_fps": REPLAY_FPS,
        "replay_executed": replay_executed,
        "status": status,
        "evidence_domain": evidence_domain,
        "field_acceptance": False,
        "field_pass_rate": None,
        "candidate_disposition": "shadow",
        "production_alignment_mode": "shadow",
        "conclusion": conclusion,
        "reasons": reasons,
        "errors": errors,
        "config": {
            "replay_fps": REPLAY_FPS,
            "offline_candidate": CANDIDATE_NAME,
            "runtime_default_candidate": None,
            "same_frames_and_timestamps": True,
            "thresholds_unchanged": None,
            "fingerprints": [],
        },
        "cases": [],
        "summary": _empty_comparison(),
        "limitations": _limitations(evidence_domain, replay_executed),
    }


def _parse_common(payload: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    errors: list[str] = []
    if payload.get("manifest_version") != MANIFEST_VERSION:
        errors.append(f"清单版本无法读取，需要 {MANIFEST_VERSION}")
    role = payload.get("manifest_role")
    domain = payload.get("evidence_domain")
    if role not in {"example", "ready", "draft"}:
        errors.append("缺失字段：manifest_role")
    if role == "example" and domain != "example_placeholder":
        errors.append("示例清单的 evidence_domain 必须是 example_placeholder")
    if role == "draft" and domain not in {"pending_human_review", "example_placeholder"}:
        errors.append("草稿清单的 evidence_domain 必须是 pending_human_review")
    if role == "ready" and domain not in {"local_synthetic", "independent_field"}:
        errors.append(
            "正式清单的 evidence_domain 只能是 local_synthetic 或 independent_field"
        )
    if "replay_fps" in payload and payload.get("replay_fps") is not None:
        fps = as_finite_number(payload.get("replay_fps"))
        if fps is None or abs(fps - REPLAY_FPS) > 1e-9:
            errors.append("采样率固定为 10 Hz")
    candidate = payload.get("offline_candidate")
    if candidate not in (None, "", CANDIDATE_NAME):
        errors.append("离线候选只能显式指定 segment_start_anchor，不能改在线默认")
    isolation = payload.get("isolation")
    if not isinstance(isolation, dict):
        errors.append("缺失字段：隔离范围")
        isolation = {}
    reference_groups = set(
        _string_list(
            isolation.get("reference_recording_groups"), "参考隔离分组", errors
        )
    )
    tuning_raw = isolation.get("tuning_recording_groups", [])
    if tuning_raw in (None, []):
        tuning_groups: set[str] = set()
    else:
        tuning_groups = set(_string_list(tuning_raw, "调参隔离分组", errors))
    return {
        "role": role if isinstance(role, str) else "",
        "domain": domain if isinstance(domain, str) else "",
        "reference_groups": reference_groups,
        "tuning_groups": tuning_groups,
    }, errors


def _parse_reference(
    entry: Any, *, ready: bool, errors: list[str]
) -> dict[str, Any] | None:
    if not isinstance(entry, dict):
        errors.append("参考条目不是对象")
        return None
    reference_id = _require_text(entry, "reference_id", errors, "参考编号")
    group = _require_text(
        entry, "recording_group", errors, f"{reference_id or '参考'} 的原始录制分组"
    )
    sop_version = _require_text(
        entry, "sop_version", errors, f"{reference_id or '参考'} 的 SOP 版本"
    )
    sop_step_id = _require_text(
        entry, "sop_step_id", errors, f"{reference_id or '参考'} 的 SOP 步骤"
    )
    step_index = _step_index(entry, errors)
    station_id = (
        _require_text(entry, "station_id", errors, f"{reference_id or '参考'} 的工位")
        if ready
        else str(entry.get("station_id") or "")
    )
    camera_id = (
        _require_text(entry, "camera_id", errors, f"{reference_id or '参考'} 的机位")
        if ready
        else str(entry.get("camera_id") or "")
    )
    if not ready:
        if entry.get("station_id") in (None, "") or entry.get("camera_id") in (
            None,
            "",
        ):
            pass
        source_rel, clip_rel = "", ""
        try:
            if entry.get("source_path"):
                source_rel = normalize_rel(entry.get("source_path"))
            if entry.get("clip_path"):
                clip_rel = normalize_rel(entry.get("clip_path"))
        except ValueError as exc:
            errors.append(str(exc))
        window = (
            _window_of(entry, errors) if isinstance(entry.get("window"), dict) else None
        )
        spec = (
            entry.get("fingerprint")
            if isinstance(entry.get("fingerprint"), dict)
            else {}
        )
        mode = spec.get("mode")
        if mode not in {"provided", "fixed_segment"}:
            errors.append("参考指纹模式只能是 provided 或 fixed_segment")
        return {
            "reference_id": reference_id,
            "recording_group": group,
            "sop_version": sop_version,
            "sop_step_id": sop_step_id,
            "sop_step_index": step_index,
            "station_id": station_id,
            "camera_id": camera_id,
            "source_path": source_rel,
            "source_sha256": str(entry.get("source_sha256") or ""),
            "clip_path": clip_rel,
            "clip_sha256": str(entry.get("clip_sha256") or ""),
            "fingerprint_mode": mode if isinstance(mode, str) else "",
        }
    source_rel, clip_rel = _rel_pair(entry, errors)
    window = _window_of(entry, errors)
    spec = _fingerprint_spec(entry, errors)
    sample_times: list[float] = []
    if spec.get("mode") == "fixed_segment":
        sample_times = _sample_times(entry, window, errors)
    return {
        "raw": entry,
        "reference_id": reference_id,
        "recording_group": group,
        "sop_version": sop_version,
        "sop_step_id": sop_step_id,
        "sop_step_index": step_index,
        "station_id": station_id,
        "camera_id": camera_id,
        "source_path": source_rel,
        "source_sha256": "",
        "clip_path": clip_rel,
        "clip_sha256": "",
        "window_pair": window,
        "fingerprint_spec": spec,
        "sample_times_sec": sample_times,
    }


def _parse_case(entry: Any, *, ready: bool, errors: list[str]) -> dict[str, Any] | None:
    if not isinstance(entry, dict):
        errors.append("盲测条目不是对象")
        return None
    case_id = _require_text(entry, "case_id", errors, "案例编号")
    scene = _scene_of(entry, errors)
    truth = _truth_of(entry.get("ground_truth"), errors)
    if scene and truth and SCENE_TRUTH[scene] != truth:
        errors.append(f"{case_id or '案例'} 的场景分类和真值不一致")
    _source_of(entry.get("ground_truth_source"), ready=ready, errors=errors)
    window = (
        _window_of(entry, errors)
        if ready or isinstance(entry.get("window"), dict)
        else None
    )
    completion = _completion_of(entry, truth, window, ready=ready, errors=errors)
    group = _require_text(
        entry, "recording_group", errors, f"{case_id or '案例'} 的原始录制分组"
    )
    reference_id = _require_text(
        entry, "reference_id", errors, f"{case_id or '案例'} 的参考编号"
    )
    sop_version = _require_text(
        entry, "sop_version", errors, f"{case_id or '案例'} 的 SOP 版本"
    )
    sop_step_id = _require_text(
        entry, "sop_step_id", errors, f"{case_id or '案例'} 的 SOP 步骤"
    )
    step_index = _step_index(entry, errors)
    if ready:
        station_id = _require_text(
            entry, "station_id", errors, f"{case_id or '案例'} 的工位"
        )
        camera_id = _require_text(
            entry, "camera_id", errors, f"{case_id or '案例'} 的机位"
        )
        confirmed_by = _require_text(
            entry, "confirmed_by", errors, f"{case_id or '案例'} 的确认人"
        )
        if entry.get("human_confirmed") is not True:
            errors.append(f"{case_id or '案例'} 未经人工确认，不能回放")
        source_rel, clip_rel = _rel_pair(entry, errors)
    else:
        station_id = str(entry.get("station_id") or "")
        camera_id = str(entry.get("camera_id") or "")
        confirmed_by = str(entry.get("confirmed_by") or "")
        source_rel, clip_rel = "", ""
        try:
            if entry.get("source_path"):
                source_rel = normalize_rel(entry.get("source_path"))
            if entry.get("clip_path"):
                clip_rel = normalize_rel(entry.get("clip_path"))
        except ValueError as exc:
            errors.append(str(exc))
    return {
        "raw": entry,
        "case_id": case_id,
        "scene": scene,
        "scene_label": SCENE_LABELS.get(scene, ""),
        "ground_truth": truth,
        "ground_truth_label": TRUTH_LABELS.get(truth, ""),
        "recording_group": group,
        "reference_id": reference_id,
        "sop_version": sop_version,
        "sop_step_id": sop_step_id,
        "sop_step_index": step_index,
        "station_id": station_id,
        "camera_id": camera_id,
        "confirmed_by": confirmed_by,
        "source_path": source_rel,
        "source_sha256": str(entry.get("source_sha256") or ""),
        "clip_path": clip_rel,
        "clip_sha256": str(entry.get("clip_sha256") or ""),
        "window_pair": window,
        "completion_sec": completion,
    }


def _duplicate_errors(ids: list[str], label: str) -> list[str]:
    seen: set[str] = set()
    errors: list[str] = []
    for item in ids:
        if not item:
            continue
        if item in seen:
            errors.append(f"重复{label}：{item}")
        seen.add(item)
    return errors


def _sop_alignment_errors(
    references: list[dict[str, Any]], cases: list[dict[str, Any]]
) -> list[str]:
    """案例必须和 reference_id 指向的参考使用同一 SOP 版本与步骤。不看工位名。"""
    by_id = {item.get("reference_id"): item for item in references}
    errors: list[str] = []
    for case in cases:
        reference = by_id.get(case.get("reference_id"))
        if reference is None:
            continue
        parts: list[str] = []
        case_version = case.get("sop_version")
        reference_version = reference.get("sop_version")
        if case_version and reference_version and case_version != reference_version:
            parts.append(
                f"sop_version 案例为 {case_version}，参考为 {reference_version}"
            )
        case_step = case.get("sop_step_id")
        reference_step = reference.get("sop_step_id")
        if case_step and reference_step and case_step != reference_step:
            parts.append(f"sop_step_id 案例为 {case_step}，参考为 {reference_step}")
        case_index = case.get("sop_step_index")
        reference_index = reference.get("sop_step_index")
        if (
            case_index is not None
            and reference_index is not None
            and case_index != reference_index
        ):
            parts.append(
                f"sop_step_index 案例为 {case_index}，参考为 {reference_index}"
            )
        if parts:
            errors.append(
                f"{case.get('case_id') or '案例'} 与参考 {case.get('reference_id')} "
                f"的 SOP 步骤不一致：{'；'.join(parts)}"
            )
    return errors


def _tuning_entries(
    payload: dict[str, Any], *, ready: bool, errors: list[str]
) -> list[dict[str, Any]]:
    raw = payload.get("tuning_materials") or []
    if not isinstance(raw, list):
        errors.append("调参素材必须是列表")
        return []
    entries: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            errors.append("调参素材不是对象")
            continue
        material_id = _require_text(item, "material_id", errors, "调参素材编号")
        group = _require_text(
            item,
            "recording_group",
            errors,
            f"{material_id or '调参素材'} 的原始录制分组",
        )
        if ready:
            source_rel, clip_rel = _rel_pair(item, errors)
        else:
            source_rel, clip_rel = "", ""
            try:
                if item.get("source_path"):
                    source_rel = normalize_rel(item.get("source_path"))
                if item.get("clip_path"):
                    clip_rel = normalize_rel(item.get("clip_path"))
            except ValueError as exc:
                errors.append(str(exc))
        entries.append(
            {
                "raw": item,
                "material_id": material_id,
                "recording_group": group,
                "source_path": source_rel,
                "source_sha256": str(item.get("source_sha256") or ""),
                "clip_path": clip_rel,
                "clip_sha256": str(item.get("clip_sha256") or ""),
            }
        )
    return entries


def _isolation_membership(
    references: list[dict[str, Any]],
    tuning: list[dict[str, Any]],
    cases: list[dict[str, Any]],
    reference_groups: set[str],
    tuning_groups: set[str],
) -> list[str]:
    errors: list[str] = []
    for reference in references:
        group = reference.get("recording_group") or ""
        if group and group not in reference_groups:
            errors.append(f"参考分组未列入隔离范围：{group}")
    for item in tuning:
        group = item.get("recording_group") or ""
        if group and group not in tuning_groups:
            errors.append(f"调参分组未列入隔离范围：{group}")
    return errors


def evaluate_manifest(
    payload: dict[str, Any],
    manifest_dir: Path,
    *,
    execute_replay: bool,
    manifest_label: str = "",
    manifest_file_sha256: str = "",
) -> dict[str, Any]:
    """检查清单；只有正式清单且没有泄漏时才回放。"""
    if not isinstance(payload, dict):
        report = _base_report(
            status="rejected",
            evidence_domain="",
            replay_executed=False,
            reasons=[],
            errors=["清单必须是 JSON 对象"],
            manifest_label=manifest_label,
            manifest_file_sha256=manifest_file_sha256,
            conclusion="清单无法读取，未回放，不能生成现场通过结论。",
        )
        return report

    common, errors = _parse_common(payload)
    references_raw = payload.get("references")
    cases_raw = payload.get("cases")
    if not isinstance(references_raw, list):
        errors.append("缺失字段：参考步骤")
        references_raw = []
    if not isinstance(cases_raw, list):
        errors.append("缺失字段：盲测案例")
        cases_raw = []
    ready = common["role"] == "ready"
    references = [
        item
        for item in (
            _parse_reference(entry, ready=ready, errors=errors)
            for entry in references_raw
        )
        if item
    ]
    cases = [
        item
        for item in (
            _parse_case(entry, ready=ready, errors=errors) for entry in cases_raw
        )
        if item
    ]
    tuning = _tuning_entries(payload, ready=ready, errors=errors)
    errors.extend(
        _duplicate_errors([item.get("reference_id", "") for item in references], "参考")
    )
    errors.extend(
        _duplicate_errors([item.get("case_id", "") for item in cases], "案例")
    )
    errors.extend(
        _duplicate_errors([item.get("material_id", "") for item in tuning], "调参素材")
    )
    known_refs = {item.get("reference_id") for item in references}
    for case in cases:
        if case.get("reference_id") and case["reference_id"] not in known_refs:
            errors.append(f"案例引用了不存在的参考：{case['reference_id']}")
    errors.extend(_sop_alignment_errors(references, cases))
    declared_groups = {
        "reference": {
            item.get("recording_group", "")
            for item in references
            if item.get("recording_group")
        },
        "tuning": {
            item.get("recording_group", "")
            for item in tuning
            if item.get("recording_group")
        },
        "blind": {
            item.get("recording_group", "")
            for item in cases
            if item.get("recording_group")
        },
    }
    errors.extend(
        _group_overlap(
            {
                "reference": set(common["reference_groups"])
                | declared_groups["reference"],
                "tuning": set(common["tuning_groups"]) | declared_groups["tuning"],
                "blind": set(common["reference_groups"]) & set()
                | declared_groups["blind"],
            }
        )
    )
    # 盲测分组只要落在隔离名单里就算重叠，即使名单里还没有对应文件。
    phantom_blind = declared_groups["blind"] & (
        set(common["reference_groups"]) | set(common["tuning_groups"])
    )
    for group in sorted(phantom_blind):
        message = f"原始录制分组重叠：{group} 同时出现在隔离素材和盲测案例"
        if message not in errors:
            errors.append(message)
    errors.extend(
        _isolation_membership(
            references,
            tuning,
            cases,
            set(common["reference_groups"]),
            set(common["tuning_groups"]),
        )
    )
    identity_rows = []
    for item in references + tuning + cases:
        declared_source = item.get("source_sha256") or ""
        if ready:
            declared_source = _declared_hash(item["raw"].get("source_sha256"))
        identity_rows.append(
            {
                "source_path": item.get("source_path") or "",
                "source_sha256": declared_source,
                "recording_group": item.get("recording_group") or "",
            }
        )
    errors.extend(_source_group_errors(identity_rows))

    domain = common["domain"]
    if not ready:
        conclusion = (
            "草稿清单待人工补全，未回放，不能生成现场通过结论。"
            if common["role"] == "draft"
            else "清单未包含经确认的独立现场录像，未回放，不能生成现场通过结论。"
        )
        report = _base_report(
            status="rejected" if errors else "not_ready",
            evidence_domain=domain,
            replay_executed=False,
            reasons=[] if errors else explain_example(payload),
            errors=errors,
            manifest_label=manifest_label,
            manifest_file_sha256=manifest_file_sha256,
            conclusion="清单检查未通过，未回放，不能生成现场通过结论。"
            if errors
            else conclusion,
        )
        return report

    if not cases and not errors:
        report = _base_report(
            status="not_ready",
            evidence_domain=domain,
            replay_executed=False,
            reasons=["无现场案例，不能生成现场通过结论。"],
            errors=[],
            manifest_label=manifest_label,
            manifest_file_sha256=manifest_file_sha256,
            conclusion="无现场案例，未回放，不能生成现场通过结论。",
        )
        return report

    library = MediaLibrary()
    file_records: list[dict[str, str]] = []
    prepared_refs: list[dict[str, Any]] = []
    for reference in references:
        media = _check_ready_entry_files(
            reference["raw"],
            role="reference",
            manifest_dir=manifest_dir,
            library=library,
            errors=errors,
            records=file_records,
        )
        if media is None:
            continue
        prepared_refs.append({**reference, **media})
    prepared_cases: list[dict[str, Any]] = []
    for case in cases:
        media = _check_ready_entry_files(
            case["raw"],
            role="blind",
            manifest_dir=manifest_dir,
            library=library,
            errors=errors,
            records=file_records,
        )
        if media is None:
            continue
        prepared_cases.append({**case, **media})
    for item in tuning:
        _check_ready_entry_files(
            item["raw"],
            role="tuning",
            manifest_dir=manifest_dir,
            library=library,
            errors=errors,
            records=file_records,
            need_window=False,
        )
    errors.extend(_hash_roles(file_records))
    if errors:
        report = _base_report(
            status="rejected",
            evidence_domain=domain,
            replay_executed=False,
            reasons=["回放前发现泄漏或清单错误，已拒绝回放。"],
            errors=_unique(errors),
            manifest_label=manifest_label,
            manifest_file_sha256=manifest_file_sha256,
            conclusion="清单被拒绝，未回放，不能生成现场通过结论。",
        )
        return report

    built: dict[str, dict[str, Any]] = {}
    public_fingerprints: list[dict[str, Any]] = []
    for reference in prepared_refs:
        spec = reference["fingerprint_spec"]
        if spec.get("mode") == "provided":
            resolved = _load_provided_fingerprint(spec, manifest_dir, errors)
        else:
            resolved = _build_fixed_fingerprint(
                reference["sample_times_sec"], reference, library, errors
            )
        if resolved is None:
            continue
        built[reference["reference_id"]] = resolved
        merged = {**reference, **resolved}
        public_fingerprints.append(_public_fingerprint(merged, resolved))
    if errors or len(built) != len(prepared_refs):
        report = _base_report(
            status="rejected",
            evidence_domain=domain,
            replay_executed=False,
            reasons=["参考指纹未能按清单冻结，已拒绝回放。"],
            errors=_unique(errors) or ["参考指纹未能按清单冻结"],
            manifest_label=manifest_label,
            manifest_file_sha256=manifest_file_sha256,
            conclusion="清单被拒绝，未回放，不能生成现场通过结论。",
        )
        report["config"]["fingerprints"] = public_fingerprints
        return report

    if not execute_replay:
        report = _base_report(
            status="checked",
            evidence_domain=domain,
            replay_executed=False,
            reasons=["清单检查通过，未回放，因此没有判定，也没有现场通过率。"],
            errors=[],
            manifest_label=manifest_label,
            manifest_file_sha256=manifest_file_sha256,
            conclusion="检查通过，未回放，不能生成现场通过结论。",
        )
        report["config"]["fingerprints"] = public_fingerprints
        report["config"]["thresholds_unchanged"] = True
        return report

    replayed_cases: list[dict[str, Any]] = []
    thresholds_ok = True
    for case in prepared_cases:
        fingerprint = built[case["reference_id"]]["fingerprint"]
        before = json.dumps(fingerprint.get("thresholds"), sort_keys=True)
        loaded = library.load_window(
            case["clip_file"],
            case["window"]["start_sec"],
            case["window"]["end_sec"],
        )
        if isinstance(loaded, str):
            errors.append(f"{case['clip_path']}：{loaded}")
            continue
        samples = loaded
        if len(samples) < 2:
            errors.append(f"{case['clip_path']}：时间窗内没有足够的有效帧")
            continue
        digest = samples_sha256(samples)
        timestamps = [round(timestamp, 6) for timestamp, _ in samples]
        baseline = run_arm(
            fingerprint,
            samples,
            ground_truth=case["ground_truth"],
            completion_sec=case["completion_sec"],
            offline_candidate=None,
        )
        candidate = run_arm(
            fingerprint,
            samples,
            ground_truth=case["ground_truth"],
            completion_sec=case["completion_sec"],
            offline_candidate=AB.CANDIDATE,
        )
        if samples_sha256(samples) != digest:
            raise RuntimeError("回放改写了样本帧")
        if json.dumps(fingerprint.get("thresholds"), sort_keys=True) != before:
            thresholds_ok = False
        if (
            baseline["offline_candidate"] is not None
            or candidate["offline_candidate"] != AB.CANDIDATE
        ):
            raise RuntimeError("离线候选没有成对传入")
        replayed_cases.append(
            {
                "case_id": case["case_id"],
                "scene": case["scene"],
                "scene_label": case["scene_label"],
                "ground_truth": case["ground_truth"],
                "ground_truth_label": case["ground_truth_label"],
                "recording_group": case["recording_group"],
                "reference_id": case["reference_id"],
                "sop_version": case["sop_version"],
                "sop_step_id": case["sop_step_id"],
                "sop_step_index": case["sop_step_index"],
                "station_id": case["station_id"],
                "camera_id": case["camera_id"],
                "source_path": case["source_path"],
                "source_sha256": case["source_sha256"],
                "clip_path": case["clip_path"],
                "clip_sha256": case["clip_sha256"],
                "window": case["window"],
                "completion_sec": case["completion_sec"],
                "sample_rate_hz": REPLAY_FPS,
                "sample_count": len(samples),
                "sample_timestamps_sec": timestamps,
                "samples_sha256": digest,
                "fingerprint_sha256": built[case["reference_id"]]["fingerprint_sha256"],
                "same_samples_for_baseline_and_candidate": True,
                "baseline": baseline,
                "candidate": candidate,
            }
        )
    if errors or len(replayed_cases) != len(prepared_cases):
        report = _base_report(
            status="rejected",
            evidence_domain=domain,
            replay_executed=False,
            reasons=["样本帧未能按清单取齐，已放弃本轮判定。"],
            errors=_unique(errors),
            manifest_label=manifest_label,
            manifest_file_sha256=manifest_file_sha256,
            conclusion="清单被拒绝，未形成回放结论，不能生成现场通过结论。",
        )
        report["config"]["fingerprints"] = public_fingerprints
        return report
    if not thresholds_ok:
        raise RuntimeError("回放改写了指纹阈值")
    comparison = compare_cases(replayed_cases)
    kind = "local_replay" if domain == "local_synthetic" else "field_review"
    note = (
        "本地合成通路的分子和分母不是现场通过率。"
        if kind == "local_replay"
        else "下列分子和分母只供复核，不是现场验收通过率。"
    )
    summary = {
        "available": True,
        "kind": kind,
        "note": note,
        "field_pass_rate": None,
        "baseline": summarize_version(replayed_cases, "baseline"),
        "candidate": summarize_version(replayed_cases, "candidate"),
        **comparison,
        "rejection_latency_sec": None,
    }
    if domain == "local_synthetic":
        conclusion = "本地合成或夹具通路已回放。这不是现场验收，没有现场通过率，候选保持 shadow。"
    else:
        conclusion = "已按清单回放供复核。本入口不下达现场验收结论，没有现场通过率，候选保持 shadow。"
    report = _base_report(
        status="replayed",
        evidence_domain=domain,
        replay_executed=True,
        reasons=[note],
        errors=[],
        manifest_label=manifest_label,
        manifest_file_sha256=manifest_file_sha256,
        conclusion=conclusion,
    )
    report["config"]["fingerprints"] = public_fingerprints
    report["config"]["thresholds_unchanged"] = True
    report["cases"] = replayed_cases
    report["summary"] = summary
    return report


def _declared_hash(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    token = value.strip().lower()
    if len(token) == 64 and all(char in "0123456789abcdef" for char in token):
        return token
    return ""


def _unique(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        result.append(item)
    return result


def assert_output_allowed(path: Path) -> str | None:
    """历史评测目录和已有文件都不写。"""
    resolved = path if path.is_absolute() else (REPO_ROOT / path)
    resolved = resolved.resolve()
    results = RESULTS_DIR.resolve()
    if resolved == results or results in resolved.parents:
        return "拒绝把盲测结果写入 eval/results，以免覆盖或混入历史评测"
    if resolved.name.startswith(HISTORICAL_PREFIXES):
        return "拒绝使用历史评测文件名"
    if resolved.exists():
        return f"拒绝覆盖已有文件：{resolved}"
    return None


def _fmt_fraction(item: dict[str, Any] | None) -> str:
    if not item:
        return "无"
    rate = "无分母" if item["rate"] is None else f"{item['count']}/{item['total']}"
    return rate if item["rate"] is None else f"{item['count']}/{item['total']}"


def print_report(report: dict[str, Any]) -> None:
    print(report["conclusion"])
    print(
        f"状态: {report['status']}  采样率: {report['replay_fps']} Hz  候选: {report['candidate_disposition']}"
    )
    print("现场验收: 否  现场通过率: 无")
    for reason in report["reasons"]:
        print(f"- {reason}")
    for error in report["errors"]:
        print(f"- {error}")
    summary = report["summary"]
    if summary.get("available"):
        print(summary["note"])
        for version in ("baseline", "candidate"):
            block = summary[version]
            print(f"[{version}]")
            print(f"  正确通过: {_fmt_fraction(block['correct_pass'])}")
            print(f"  提前通过: {_fmt_fraction(block['early_pass'])}")
            print(f"  误放: {_fmt_fraction(block['false_accept'])}")
            print(f"  待复核 · 正样本: {_fmt_fraction(block['review_positive'])}")
            print(f"  待复核 · 负样本: {_fmt_fraction(block['review_negative'])}")
            print(
                f"  窗口结束未判定 · 正样本: {_fmt_fraction(block['undecided_positive'])}"
            )
            print(
                f"  窗口结束未判定 · 负样本: {_fmt_fraction(block['undecided_negative'])}"
            )
            latency = block["confirm_latency_sec"]
            if latency["samples"]:
                print(
                    f"  确认时延（相对人工完成时刻）: 均值 {latency['mean']} 秒 / "
                    f"P95 {latency['p95']} 秒 / n={latency['samples']}"
                )
            else:
                print("  确认时延（相对人工完成时刻）: 无正确通过样本")
            print(f"  {block['rejection_latency_note']}")
        print(f"新增误放: {summary['new_false_accept_cases'] or '无'}")
        print(f"新增提前通过: {summary['new_early_pass_cases'] or '无'}")
        print(f"减少误拦: {summary['false_reject_reduced_cases'] or '无'}")
        for case in report["cases"]:
            print(
                f"  {case['case_id']} | {case['ground_truth_label']} | {case['scene_label']} | "
                f"基线 {case['baseline']['verdict']} {case['baseline']['reason'] or case['baseline']['engine_reason']} | "
                f"候选 {case['candidate']['verdict']} {case['candidate']['reason'] or case['candidate']['engine_reason']}"
            )
    for fingerprint in report["config"]["fingerprints"]:
        print(
            f"指纹 {fingerprint['reference_id']} {fingerprint['mode']} "
            f"{fingerprint['fingerprint_sha256']} 来源 {fingerprint['source_path']}"
        )


def load_manifest(path: Path) -> tuple[dict[str, Any], str]:
    raw = path.read_bytes()
    payload = json.loads(raw.decode("utf-8"))
    return payload, hashlib.sha256(raw).hexdigest()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="独立现场盲测离线检查与回放")
    parser.add_argument("--manifest", default="", help="版本化 JSON 清单")
    parser.add_argument(
        "--check", action="store_true", help="只检查，不回放，不给现场结论"
    )
    parser.add_argument(
        "--output", default="", help="结果 JSON。已有文件和 eval/results 都不会写"
    )
    parser.add_argument(
        "--hash-file", default="", help="打印本地文件 SHA256，供填写清单"
    )
    parser.add_argument(
        "--hash-fingerprint", default="", help="打印已确认指纹的规范 SHA256"
    )
    args = parser.parse_args(argv)

    if args.hash_file:
        target = Path(args.hash_file)
        if not target.is_file():
            print(f"缺失素材：{args.hash_file}", file=sys.stderr)
            return 2
        print(file_sha256(target))
        return 0
    if args.hash_fingerprint:
        target = Path(args.hash_fingerprint)
        if not target.is_file():
            print(f"缺失素材：{args.hash_fingerprint}", file=sys.stderr)
            return 2
        try:
            payload = json.loads(target.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            print("指纹文件不是 JSON", file=sys.stderr)
            return 2
        fingerprint = (
            payload.get("fingerprint")
            if isinstance(payload, dict) and "fingerprint" in payload
            else payload
        )
        if not isinstance(fingerprint, dict):
            print("指纹文件不可用", file=sys.stderr)
            return 2
        print(canonical_sha256(fingerprint))
        return 0
    if not args.manifest:
        print("需要 --manifest", file=sys.stderr)
        return 2

    manifest_path = Path(args.manifest)
    if not manifest_path.is_absolute():
        manifest_path = (REPO_ROOT / manifest_path).resolve()
    if not manifest_path.is_file():
        print(f"缺失素材：{args.manifest}", file=sys.stderr)
        return 2
    try:
        payload, digest = load_manifest(manifest_path)
    except json.JSONDecodeError:
        print("清单不是 JSON", file=sys.stderr)
        return 2
    report = evaluate_manifest(
        payload,
        manifest_path.parent,
        execute_replay=not args.check,
        manifest_label=args.manifest,
        manifest_file_sha256=digest,
    )
    if args.output:
        output = Path(args.output)
        problem = assert_output_allowed(output)
        if problem:
            print(problem, file=sys.stderr)
            return 2
        destination = output if output.is_absolute() else REPO_ROOT / output
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(
            json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
            encoding="utf-8",
        )
        print(f"结果已写入: {destination}")
    print_report(report)
    if report["status"] == "rejected":
        return 2
    if report["status"] == "not_ready" and not args.check:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
