#!/usr/bin/env python3
"""根据误放行、误拦截、复核率和时延决定参考对齐能否离开 shadow。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages" / "edge"))

from src.engine.eval_baseline import evaluate_baseline  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="评估 SOP 视觉判定是否允许 active")
    parser.add_argument("report", type=Path, help="包含 should_reject/false_accept 等计数字段的 JSON")
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()
    raw = json.loads(args.report.read_text(encoding="utf-8"))
    result = evaluate_baseline(raw)
    text = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(text + "\n", encoding="utf-8")
    print(text)
    print("参考对齐建议模式:", result["alignment_mode"])
    return 0 if result["passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
