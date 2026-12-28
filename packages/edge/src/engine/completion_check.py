"""完工视觉比对检测器。

先在产品 ROI 内做亮度归一化和几何对齐，再综合灰度相关性、边缘重合度与
绝对差异。高分且 VLM 同意才 PASS，灰区或模型分歧进入 REVIEW，避免轻微机位、
光照变化直接造成误报，也避免背景相似掩盖小范围装配缺陷。
"""

from __future__ import annotations

import base64
import math
from pathlib import Path
from typing import Sequence

import cv2
import numpy as np
from loguru import logger


Roi = tuple[float, float, float, float]


class VisualInspector:
    MAX_WIDTH = 640
    MAX_HEIGHT = 480
    PASS_THRESHOLD = 0.82
    REVIEW_THRESHOLD = 0.58
    SIMILARITY_THRESHOLD = PASS_THRESHOLD

    def __init__(
        self,
        vlm_client,
        yolo_detector,
        *,
        allowed_root: str | Path | None = None,
        pass_threshold: float = PASS_THRESHOLD,
        review_threshold: float = REVIEW_THRESHOLD,
    ) -> None:
        self.vlm = vlm_client
        self.detector = yolo_detector
        self.allowed_root = (
            Path(allowed_root).resolve()
            if allowed_root is not None
            else Path(__file__).resolve().parents[4] / "data"
        )
        self.pass_threshold = float(pass_threshold)
        self.review_threshold = float(review_threshold)
        if not 0.0 <= self.review_threshold < self.pass_threshold <= 1.0:
            raise ValueError("完工比对阈值需满足 0 <= review < pass <= 1")

    def inspect(
        self,
        frame: np.ndarray,
        reference_image_path: str | Sequence[str] | np.ndarray,
        check_items: list[str],
        *,
        roi: Roi | None = None,
    ) -> dict:
        references = (
            [(Path("frozen-product"), reference_image_path)]
            if isinstance(reference_image_path, np.ndarray)
            else self._load_references(reference_image_path)
        )
        if isinstance(references, dict):
            return references
        if frame is None or not getattr(frame, "size", 0):
            return {"result": "ERROR", "message": "当前完工图为空"}

        scored: list[dict] = []
        for path, ref_image in references:
            try:
                current_roi = self._crop_roi(frame, roi)
                reference_roi = self._crop_roi(ref_image, roi)
            except ValueError as exc:
                return {"result": "ERROR", "message": str(exc)}
            current, reference, alignment = self._prepare_pair(current_roi, reference_roi)
            score_parts = self._similarity_components(current, reference)
            scored.append(
                {
                    "path": str(path),
                    "score": score_parts["combined"],
                    "components": score_parts,
                    "alignment": alignment,
                    "current": current,
                    "reference": reference,
                }
            )

        best = max(scored, key=lambda item: item["score"])
        score = float(best["score"])
        public_scores = [
            {
                "reference": item["path"],
                "score": round(float(item["score"]), 4),
                "components": item["components"],
                "alignment": item["alignment"],
            }
            for item in scored
        ]

        if score < self.review_threshold:
            return self._result(
                "FAIL",
                score,
                check_items,
                public_scores,
                message="对齐后的产品区域与所有标准参考差异明显",
            )

        # 逐项独立询问。整体相似或其中一项通过均不能为其它检查项生成通过记录。
        if not check_items or any(not isinstance(name, str) or not name.strip() for name in check_items):
            return {"result": "REVIEW", "message": "缺少有效完工检查项", "check_items": []}
        checks = []
        vlm_error = False
        for name in check_items:
            answer = self._vlm_compare(best["current"], best["reference"], [name])
            vlm_error |= bool(answer.get("error"))
            passed = (
                answer.get("matches_expected") is True
                and not answer.get("error") and not answer.get("ng_violation")
                and not answer.get("needs_human_review") and not answer.get("idle")
            )
            checks.append({"name": name, "passed": passed, "confidence": answer.get("confidence")})
        vlm_ok = all(item["passed"] for item in checks)
        if score >= self.pass_threshold and vlm_ok and not vlm_error:
            result = "PASS"
            message = "视觉相似度与语义复核均通过"
        elif vlm_error:
            result = "REVIEW"
            message = "视觉比对已完成，但语义复核失败，需人工确认"
        elif score >= self.pass_threshold:
            result = "REVIEW"
            message = "视觉相似度较高但语义复核不一致，需人工确认"
        else:
            result = "REVIEW"
            message = "视觉相似度处于灰区，需人工确认"

        detections = self.detector.detect(frame) if self.detector is not None else []
        report = self._result(
            result,
            score,
            check_items,
            public_scores,
            message=message,
            vlm_analysis={"matches_expected": vlm_ok, "items": checks},
            detected_features=[getattr(d, "class_name", "") for d in detections],
        )
        report["check_items"] = checks
        return report

    def inspect_pilot(self, frame: np.ndarray, snapshot: dict) -> dict:
        """只使用冻结的成品图片，不回退到动作关键帧或本地路径。"""
        from shared.fixture_pilot import decode_reference

        pilot = snapshot["release_policy"]["pilot"]
        try:
            reference = decode_reference(pilot.get("reference_b64"))
            return self.inspect(frame, reference, pilot["items"])
        except (ValueError, KeyError, cv2.error) as exc:
            return {"result": "REVIEW", "check_items": [], "message": str(exc)}

    def _load_references(self, raw_paths: str | Sequence[str]) -> list[tuple[Path, np.ndarray]] | dict:
        paths = [raw_paths] if isinstance(raw_paths, str) else list(raw_paths)
        if not paths:
            return {"result": "ERROR", "message": "未配置标准参考图"}
        loaded: list[tuple[Path, np.ndarray]] = []
        for raw in paths:
            path = Path(raw).resolve()
            try:
                path.relative_to(self.allowed_root)
            except ValueError:
                return {"result": "ERROR", "message": f"参考图路径不在允许目录内: {path}"}
            image = cv2.imread(str(path))
            if image is None:
                return {"result": "ERROR", "message": f"参考图加载失败: {path.name}"}
            loaded.append((path, image))
        return loaded

    @classmethod
    def _prepare_pair(cls, current: np.ndarray, reference: np.ndarray) -> tuple[np.ndarray, np.ndarray, dict]:
        target_size = cls._bounded_size(reference.shape[1], reference.shape[0])
        ref = cv2.resize(reference, target_size, interpolation=cv2.INTER_AREA)
        cur = cv2.resize(current, target_size, interpolation=cv2.INTER_AREA)
        aligned, alignment = cls._align_ecc(cur, ref)
        return aligned, ref, alignment

    @classmethod
    def _bounded_size(cls, width: int, height: int) -> tuple[int, int]:
        scale = min(cls.MAX_WIDTH / width, cls.MAX_HEIGHT / height, 1.0)
        return max(16, int(round(width * scale))), max(16, int(round(height * scale)))

    @staticmethod
    def _crop_roi(image: np.ndarray, roi: Roi | None) -> np.ndarray:
        if roi is None:
            return image
        height, width = image.shape[:2]
        x1, y1, x2, y2 = roi
        if max(abs(v) for v in roi) <= 1.0:
            x1, x2 = x1 * width, x2 * width
            y1, y2 = y1 * height, y2 * height
        x1i, y1i = max(0, int(round(x1))), max(0, int(round(y1)))
        x2i, y2i = min(width, int(round(x2))), min(height, int(round(y2)))
        if x2i - x1i < 16 or y2i - y1i < 16:
            raise ValueError("完工比对 ROI 无效或过小")
        return image[y1i:y2i, x1i:x2i]

    @staticmethod
    def _gray_normalized(image: np.ndarray) -> np.ndarray:
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
        return cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(gray)

    @classmethod
    def _align_ecc(cls, current: np.ndarray, reference: np.ndarray) -> tuple[np.ndarray, dict]:
        current_gray = cls._gray_normalized(current)
        reference_gray = cls._gray_normalized(reference)
        warp = np.eye(2, 3, dtype=np.float32)
        criteria = (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 60, 1e-5)
        try:
            correlation, warp = cv2.findTransformECC(
                reference_gray.astype(np.float32) / 255.0,
                current_gray.astype(np.float32) / 255.0,
                warp,
                cv2.MOTION_EUCLIDEAN,
                criteria,
            )
            aligned = cv2.warpAffine(
                current,
                warp,
                (reference.shape[1], reference.shape[0]),
                flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
                borderMode=cv2.BORDER_REFLECT,
            )
            return aligned, {"used": True, "ecc": round(float(correlation), 4)}
        except cv2.error as exc:
            logger.debug("ECC 对齐失败，回退到缩放后直接比较: {}", exc)
            return current, {"used": False, "ecc": None}

    @classmethod
    def _similarity_components(cls, current: np.ndarray, reference: np.ndarray) -> dict[str, float]:
        cur = cls._gray_normalized(current)
        ref = cls._gray_normalized(reference)
        correlation = float(cv2.matchTemplate(cur, ref, cv2.TM_CCOEFF_NORMED)[0, 0])
        if not math.isfinite(correlation):
            correlation = 1.0 if np.array_equal(cur, ref) else 0.0
        correlation = min(1.0, max(0.0, correlation))

        cur_edges = cv2.Canny(cur, 60, 160) > 0
        ref_edges = cv2.Canny(ref, 60, 160) > 0
        edge_total = int(cur_edges.sum() + ref_edges.sum())
        edge_dice = 1.0 if edge_total == 0 and np.array_equal(cur, ref) else 0.0
        if edge_total:
            edge_dice = 2.0 * float(np.logical_and(cur_edges, ref_edges).sum()) / edge_total

        absolute = 1.0 - float(np.mean(cv2.absdiff(cur, ref))) / 255.0
        # JPEG 与亚像素对齐会让细边缘轻微错位，边缘项只作缺件/轮廓变化的辅助证据。
        combined = 0.55 * correlation + 0.15 * edge_dice + 0.30 * absolute
        return {
            "correlation": round(correlation, 4),
            "edge_dice": round(edge_dice, 4),
            "absolute": round(absolute, 4),
            "combined": round(min(1.0, max(0.0, combined)), 4),
        }

    def _vlm_compare(self, current: np.ndarray, reference: np.ndarray, check_items: list[str]) -> dict:
        if self.vlm is None:
            return {"matches_expected": False, "confidence": 0.0, "error": "vlm_unavailable"}
        ok, buffer = cv2.imencode(".jpg", reference, [cv2.IMWRITE_JPEG_QUALITY, 85])
        if not ok:
            return {"matches_expected": False, "confidence": 0.0, "error": "reference_encode_failed"}
        reference_b64 = base64.b64encode(buffer).decode("ascii")
        items_desc = "\n".join(f"- {item}" for item in check_items)
        prompt_ctx = {
            "steps": [
                {
                    "name": "完工检验",
                    "description": f"对比标准参考图与当前完工图，逐项检查:\n{items_desc}",
                    "action_type": "inspect",
                    "ok_criteria": "所有检查项均与标准参考一致且无可见缺陷",
                    "ng_criteria": "检查项缺失、错装、偏位、破损或外观异常",
                    "reference_frame_b64": reference_b64,
                }
            ],
            "current_step_index": 0,
        }
        return self.vlm.classify_action([current], prompt_ctx)

    @staticmethod
    def _result(
        result: str,
        score: float,
        check_items: list[str],
        reference_scores: list[dict],
        *,
        message: str,
        vlm_analysis: dict | None = None,
        detected_features: list[str] | None = None,
    ) -> dict:
        return {
            "result": result,
            "similarity_score": round(score, 4),
            "vlm_analysis": vlm_analysis,
            "detected_features": detected_features or [],
            "check_items": check_items,
            "reference_scores": reference_scores,
            "message": message,
        }
