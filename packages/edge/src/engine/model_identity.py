"""启动时核对注册表哈希，并把实际模型身份写入证据。"""

from __future__ import annotations

import json
import hashlib
from dataclasses import asdict, dataclass
from pathlib import Path

from src.inference.model_manager import ModelManager


def verify_detector(path: Path, config: dict) -> dict:
    """模型和映射分别固定摘要；旧模型只允许检测，不提供料号。"""
    digest = ModelManager._sha256_file(path)
    if digest != config.get("model_sha256"):
        raise ValueError("模型 SHA256 不匹配")
    version = config.get("model_version")
    if not isinstance(version, str) or not version.strip():
        raise ValueError("缺少 model_version")
    if config.get("legacy_coco") is True and not config.get("labels"):
        return {"model_version": version, "model_sha256": digest}
    raw = Path(config["labels"]).read_bytes()
    checksum = hashlib.sha256(raw).hexdigest()
    if checksum != config.get("labels_sha256"):
        raise ValueError("标签 SHA256 不匹配")
    data = json.loads(raw)
    names = data["class_names"]
    mapping = data.get("class_to_part_no", {})
    if (
        data.get("model_version", version) != version
        or not isinstance(names, list)
        or not names
        or not all(isinstance(n, str) and n.strip() for n in names)
        or len(set(names)) != len(names)
        or not isinstance(mapping, dict)
        or any(k not in names or not isinstance(v, str) or not v.strip() for k, v in mapping.items())
    ):
        raise ValueError("标签或模型版本不匹配")
    return dict(
        model_version=version, model_sha256=digest, labels_sha256=checksum, class_names=names, class_to_part_no=mapping
    )


_PLACEHOLDER_PREFIXES = (
    "a3b4c5d6e7f8a9b0",
    "f8a9b0c1d2e3f4a5",
)


@dataclass(frozen=True)
class ModelIdentity:
    ready: bool
    reason: str
    key: str
    version: str
    sha256: str
    vlm_model: str

    def as_dict(self) -> dict[str, str | bool]:
        return asdict(self)


def is_placeholder_hash(value: str) -> bool:
    text = value.strip().lower()
    if not text or text in {"placeholder", "todo", "changeme"}:
        return True
    return any(text.startswith(prefix) for prefix in _PLACEHOLDER_PREFIXES)


def resolve_model_identity(
    *,
    model_key: str,
    model_path: Path | None,
    vlm_model: str,
    repo_root: Path | None = None,
) -> ModelIdentity:
    """只校验本地文件，不在识别循环里下载权重。"""
    manager = ModelManager(repo_root=repo_root)
    try:
        spec = manager.get_spec(model_key)
    except (FileNotFoundError, KeyError, OSError, ValueError):
        return ModelIdentity(False, "registry_unavailable", model_key, "", "", vlm_model)

    version = spec.version
    if not spec.hash_verified or is_placeholder_hash(spec.hash_sha256):
        return ModelIdentity(False, "hash_unverified", model_key, version, "", vlm_model)
    path = model_path or manager.resolved_path(model_key)
    if not path.is_file():
        return ModelIdentity(False, "model_missing", model_key, version, "", vlm_model)
    digest = ModelManager._sha256_file(path)
    if digest.lower() != spec.hash_sha256.lower():
        return ModelIdentity(False, "hash_mismatch", model_key, version, digest, vlm_model)
    return ModelIdentity(True, "", model_key, version, digest, vlm_model)
