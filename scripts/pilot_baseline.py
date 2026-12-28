"""冻结回放代码与环境指纹，不复制录像、环境变量、密钥或模型。"""

import argparse
import hashlib
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def sha(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def git(*args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=ROOT).decode().strip()


def fingerprint() -> dict:
    files = git("ls-files", "-z", "--cached", "--others", "--exclude-standard", "--",
                "packages", "scripts", "models/registry.yaml", "eval/fixture_pilot.example.json",
                "eval/reference_blind_manifest.example.json", ".github/workflows/ci.yml")
    sources = {}
    for name in sorted(set(files.split("\0")) - {""}):
        path = ROOT / name
        if path.suffix in {".py", ".ts", ".vue", ".cjs", ".toml", ".lock", ".yaml", ".yml", ".json"}:
            sources[name] = sha(path) if path.is_file() and not path.is_symlink() else None
    env = {}
    for package in ("edge", "server"):
        python = ROOT / "packages" / package / ".venv/bin/python"
        probe = (
            "import importlib.metadata as md,json,platform;"
            "print(json.dumps([platform.python_version(),platform.machine(),"
            "sorted((d.name,d.version) for d in md.distributions())]))"
        )
        env[package] = json.loads(subprocess.check_output([python, "-IB", "-c", probe]))
    model = ROOT / "models/yolo/yolox_tiny.onnx"
    return {"head": git("rev-parse", "HEAD"), "files": sources, "python": env,
            "default_detector": sha(model) if model.is_file() else None}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    state = fingerprint()
    if args.verify:
        if json.loads(args.output.read_text(encoding="utf-8")) != state:
            raise SystemExit("代码、依赖、模型或 Git 基点已改变，请重新评审候选")
    else:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(state, stream, indent=2, ensure_ascii=False, sort_keys=True)
    print(f"{len(state['files'])} 项，基线 SHA256：{sha(args.output)}")


if __name__ == "__main__":
    main()
