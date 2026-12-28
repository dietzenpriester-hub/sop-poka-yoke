"""汇总 ``validate_sop_pipeline.py`` 的多组实验结果为对照表。

用于控制变量实验：把若干 ``<run-id>_summary.json`` 并排成一张表，
列出取景/里程碑密度这两个自变量，以及召回、四类误通过、延迟和卡点归因。

用法::

    packages/edge/.venv/bin/python scripts/summarize_alignment_experiments.py \\
        --runs e1_full e1_a_heatopt e1_b_benchhand --title "实验1 取景"
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def load(results_dir: Path, run_id: str) -> dict | None:
    path = results_dir / f"{run_id}_summary.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def row_of(run_id: str, data: dict) -> dict:
    experiment = data.get("experiment") or {}
    crop = experiment.get("crop")
    negative = data["negative"]
    positive = data["positive"]
    return {
        "run_id": run_id,
        "crop": ",".join(f"{value:g}" for value in crop) if crop else "全画面",
        "crop_area": experiment.get("crop_area_ratio", 1.0),
        "frames_per_segment": experiment.get("frames_per_segment", 4),
        "max_sequence_frames": experiment.get("max_sequence_frames", 8),
        "segments": data["segmentation"]["segment_count"],
        "mode": data["segmentation"]["mode"],
        "positive": positive,
        "reverse": negative["reverse_order"],
        "cross": negative["cross_segment"],
        "skip_middle": negative["skip_middle"],
        "mirrored": negative["mirrored"],
        "latency_p95": data["alignment_latency_ms"]["p95"],
        "roi_areas": positive.get("roi_area_ratios") or [],
        "blockers": positive.get("failure_blockers") or {},
    }


def fraction(item: dict) -> str:
    return f"{item['count']}/{item['total']} ({item['rate']:.1%})"


def main() -> int:
    parser = argparse.ArgumentParser(description="汇总对齐实验对照表")
    parser.add_argument("--runs", nargs="+", required=True)
    parser.add_argument("--results-dir", default="eval/results")
    parser.add_argument("--title", default="对照表")
    parser.add_argument("--output", default=None, help="可选：把汇总写成 JSON")
    args = parser.parse_args()

    results_dir = REPO_ROOT / args.results_dir
    rows = []
    for run_id in args.runs:
        data = load(results_dir, run_id)
        if data is None:
            print(f"（缺失）{run_id}")
            continue
        rows.append(row_of(run_id, data))

    print(f"\n══ {args.title} ══")
    header = (
        f"{'run':<18}{'裁剪框':<24}{'面积':>7}{'kf/段':>7}{'seq':>5}{'段数':>6}"
        f"{'正样本通过':>16}{'跨片段误通过':>18}{'倒序误通过':>16}{'P95ms':>8}"
    )
    print(header)
    print("-" * len(header))
    for row in rows:
        print(
            f"{row['run_id']:<18}{row['crop']:<24}{row['crop_area']:>7.1%}"
            f"{row['frames_per_segment']:>7}{row['max_sequence_frames']:>5}{row['segments']:>6}"
            f"{fraction(row['positive']):>16}{fraction(row['cross']):>18}"
            f"{fraction(row['reverse']):>16}{row['latency_p95']:>8.3f}"
        )
    print()
    for row in rows:
        print(f"  {row['run_id']}: 分段模式={row['mode']}"
              f" / ROI 面积取值={row['roi_areas']}"
              f" / 开始态直达={fraction(row['skip_middle'])}"
              f" / 镜像={fraction(row['mirrored'])}")
        if row["blockers"]:
            print(f"      失败卡点: {row['blockers']}")

    if args.output:
        output = REPO_ROOT / args.output
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(
            json.dumps({"title": args.title, "rows": rows}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"\n已写入: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
