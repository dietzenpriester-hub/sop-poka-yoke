"""启动时核对注册表哈希，并把实际模型身份写入证据。"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path

from src.inference.model_manager import ModelManager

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
