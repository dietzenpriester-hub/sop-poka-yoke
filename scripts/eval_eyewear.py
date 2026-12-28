"""固定机位眼镜工位离线回放。只读取本地视频，输出到全新目录。"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages/edge"))
from src.engine.eyewear_final import (
    FinalStandard,
    final_check,
    prepack_times,
)
from src.engine.eyewear_receipts import order_template, reconcile
from src.engine.eyewear_review import build_report
from src.engine.eyewear_vision import crop, frames, get_templates, observe

PROFILE = ROOT / "eval/eyewear_9821.json"


def digest(path: Path) -> str:
    if not path.is_file():
        raise ValueError(f"只接受本地文件：{path}")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def evidence(video, config, windows, out, standard):
    # 仅导出候选峰值邻域，避免输出整帧无关人员及工位信息。
    targets = {}
    checks = {}
    samples = {w["id"]: [] for w in windows}
    tiles_final = []
    for window in windows:
        for sec in prepack_times(window):
            checks[round(sec * config["fps"])] = (window["id"], sec)
        for kind in ("patch", "scanner", "tray"):
            items = [window["tray"]] if kind == "tray" else window[kind]
            for index, event in enumerate(items, 1):
                if event:
                    name = f"{window['id']}-{kind}-{index}"
                    event["image"] = f"{name}.jpg"
                    targets.setdefault(
                        round(event["peak_sec"] * config["fps"]), []
                    ).append((event, name))
    last = max([*targets, *checks], default=-1)
    for i, image, _ in frames(video, config, config["sample_every"]):
        if i in checks:
            cycle_id, sec = checks[i]
            name = f"{cycle_id}-prepack-{i}.jpg"
            sample = {"sec": sec, "image": name}
            if standard:
                sample["scores"] = standard.compare(
                    cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
                )
                boxes = list(standard.boxes.values())
                box = [
                    min(r[0] for r in boxes),
                    min(r[1] for r in boxes),
                    max(r[2] for r in boxes),
                    max(r[3] for r in boxes),
                ]
            else:
                box = [0, 830, 810, 1430]
            region = crop(image, box)
            if not cv2.imwrite(str(out / name), region):
                raise OSError("成品复检画面导出失败")
            sample["box"] = box
            samples[cycle_id].append(sample)
            tile = np.full((246, 300, 3), 32, dtype=np.uint8)
            scale = min(296 / region.shape[1], 212 / region.shape[0])
            preview = cv2.resize(region, None, fx=scale, fy=scale)
            h, w = preview.shape[:2]
            tile[:h, (300 - w) // 2 : (300 - w) // 2 + w] = preview
            cv2.putText(
                tile,
                f"{cycle_id}  {sec:.1f}s",
                (10, 235),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.55,
                (240, 240, 240),
                1,
                cv2.LINE_AA,
            )
            tiles_final.append(tile)
        for event, name in targets.get(i, []):
            x, y, x2, y2 = event["box"]
            pad = 65 if "patch" in name else 20
            region = image[y - pad : y2 + pad, x - pad : x2 + pad]
            if not cv2.imwrite(str(out / event["image"]), region):
                raise OSError("关键帧保存失败")
        if i >= last:
            break
    for window in windows:
        window["final_check"] = final_check(window, samples[window["id"]], standard)
    if tiles_final:
        while len(tiles_final) % 3:
            tiles_final.append(np.zeros_like(tiles_final[0]))
        rows = [
            np.hstack(tiles_final[i : i + 3]) for i in range(0, len(tiles_final), 3)
        ]
        if not cv2.imwrite(str(out / "prepack.jpg"), np.vstack(rows)):
            raise OSError("复检总览生成失败")
    if not targets:
        return
    tiles = []
    for entries in targets.values():
        for event, name in entries:
            tile = np.full((224, 248, 3), 32, dtype=np.uint8)
            region = cv2.imread(str(out / event["image"]))
            scale = min(240 / region.shape[1], 182 / region.shape[0])
            region = cv2.resize(region, None, fx=scale, fy=scale)
            h, w = region.shape[:2]
            left = (248 - w) // 2
            tile[5 : 5 + h, left : left + w] = region
            cv2.putText(
                tile,
                f"{name}  {event['peak_sec']:.1f}s",
                (8, 210),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.53,
                (240, 240, 240),
                1,
                cv2.LINE_AA,
            )
            tiles.append(tile)
    while len(tiles) % 4:
        tiles.append(np.zeros_like(tiles[0]))
    if not cv2.imwrite(
        str(out / "overview.jpg"),
        np.vstack([np.hstack(tiles[i : i + 4]) for i in range(0, len(tiles), 4)]),
    ):
        raise OSError("复核总览生成失败")


def _short_clip(video: Path, cycle: dict) -> str | None:
    if not cycle["tray"]:
        return None
    start = max(cycle["start"], cycle["tray"]["start"] - 3)
    duration = min(4, cycle["end"] - start)
    data = subprocess.check_output(
        [
            "ffmpeg",
            "-nostdin",
            "-loglevel",
            "error",
            "-ss",
            str(start),
            "-i",
            str(video),
            "-t",
            str(duration),
            "-an",
            "-map_metadata",
            "-1",
            "-vf",
            "crop=810:600:0:830",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "frag_keyframe+empty_moov",
            "-f",
            "mp4",
            "pipe:1",
        ],
        timeout=60,
    )
    return base64.b64encode(data).decode("ascii")


def _submission(report: dict, cycle: dict, out: Path, station: str) -> dict:
    assessment, receipt = cycle["assessment"], cycle["receipt"]
    samples = []
    for frame in cycle["final_check"]["samples"]:
        scores = frame.get("scores")
        sample = {
            "sec": frame["sec"],
            "jpeg": base64.b64encode((out / frame["image"]).read_bytes()).decode(
                "ascii"
            ),
        }
        if scores:
            sample.update(
                left=scores["left"]["correlation"],
                right=scores["right"]["correlation"],
                consistent=all(score["consistent"] for score in scores.values()),
            )
        samples.append(sample)
    end_times = [cycle["manual"]["packed_sec"]]
    if cycle["tray"]:
        end_times.append(cycle["tray"]["start"])
    return {
        **{
            k: report[k]
            for k in (
                "mode",
                "release_allowed",
                "video_sha256",
                "profile_sha256",
                "standard_sha256",
                "receipts_sha256",
                "orders_sha256",
                "same_as_reference",
            )
        },
        "station_code": station,
        "cycle": cycle["id"],
        "start": cycle["start"],
        "end": cycle["end"],
        "cutoff": min((t for t in end_times if t is not None), default=None),
        "result": assessment["disposition"],
        **assessment["sides"],
        "patch_times": [e["peak_sec"] for e in cycle["patch"]],
        "scan_times": [e["peak_sec"] for e in cycle["scanner"]],
        "receipt": receipt["result"],
        "receipt_sec": receipt.get("sec"),
        "workorder_id": receipt.get("workorder_id"),
        "final_check": cycle["final_check"]["result"],
        "warnings": assessment["warnings"],
        "defects": assessment["defects"],
        "frames": samples,
    }


def publish(report: dict, args: argparse.Namespace) -> None:
    import httpx

    # 只允许提交到显式指定的回环端口；不向代理、重定向地址或日志传递凭据。
    headers = {"Authorization": "Bearer " + os.environ["SOP_SHADOW_TOKEN"]}
    with httpx.Client(
        base_url=f"http://127.0.0.1:{args.publish_port}",
        headers=headers,
        trust_env=False,
        timeout=30,
        follow_redirects=False,
    ) as client:
        for cycle in report["cycles"]:
            payload = _submission(report, cycle, args.out, args.station)
            if args.include_clips:
                payload["clip"] = _short_clip(args.video, cycle)
            response = client.post("/api/eyewear-reviews/", json=payload)
            if not response.is_success:
                raise SystemExit(
                    f"{cycle['id']} 旁路入库失败 HTTP {response.status_code}，本地报告已保留"
                )
            result = response.json()
            print(
                cycle["id"],
                "旁路记录",
                result["id"],
                "已新增" if result["created"] else "已存在",
            )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path)
    parser.add_argument(
        "--reference", type=Path, help="固定标定片，默认使用输入片并校验指纹"
    )
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--review", type=Path)
    parser.add_argument(
        "--standard", type=Path, help="固定姿态的成品标准配置，需同目录 finished.png"
    )
    parser.add_argument("--orders", type=Path, help="已确认的工单及同步规则 JSON")
    parser.add_argument("--receipts", type=Path, help="独立扫码枪的完整采集 JSON")
    parser.add_argument(
        "--publish-port",
        type=int,
        help="回放完成后同步到本机 API 端口，需 SOP_SHADOW_TOKEN",
    )
    parser.add_argument("--station", help="工位的边缘设备编号")
    parser.add_argument(
        "--include-clips",
        action="store_true",
        help="同时提交装盘前后局部无声短片，需 ffmpeg",
    )
    args = parser.parse_args()
    if args.publish_port is not None:
        if not (
            1 <= args.publish_port <= 65535
            and args.station
            and os.getenv("SOP_SHADOW_TOKEN")
        ):
            parser.error("入库需要有效端口、--station 和 SOP_SHADOW_TOKEN")
    elif args.include_clips or args.station:
        parser.error("旁路同步需指定 --publish-port")
    if args.out.exists():
        parser.error("输出目录已存在，请另选新目录")
    config = json.loads(PROFILE.read_text(encoding="utf-8"))
    standard = (
        FinalStandard.load(args.standard, config["frame_size"])
        if args.standard
        else None
    )
    reference = args.reference or args.video
    if digest(reference) != config["reference_sha256"]:
        parser.error("标定片指纹不匹配，不能用待测视频自行标定")
    identity = {"video_sha256": digest(args.video), "profile_sha256": digest(PROFILE)}
    windows, duration = observe(args.video, config, get_templates(reference, config))
    review = (
        json.loads(args.review.read_text(encoding="utf-8")) if args.review else None
    )
    orders = (
        json.loads(args.orders.read_text(encoding="utf-8")) if args.orders else None
    )
    if args.publish_port and orders and orders.get("station_id") != args.station:
        parser.error("工单绑定的工位与提交目标不一致")
    receipts = (
        json.loads(args.receipts.read_text(encoding="utf-8")) if args.receipts else None
    )
    template, report = build_report(windows, identity, review)
    report.update(
        duration_sec=duration,
        profile=config["profile"],
        reference_sha256=config["reference_sha256"],
        same_as_reference=identity["video_sha256"] == config["reference_sha256"],
        unassigned_tail_sec=round(duration - windows[-1]["end"], 3),
    )
    args.out.mkdir(mode=0o700, parents=True)
    report["standard_revision"] = standard.revision if standard else None
    report["standard_sha256"] = digest(args.standard) if standard else None
    report["orders_sha256"] = digest(args.orders) if args.orders else None
    report["receipts_sha256"] = digest(args.receipts) if args.receipts else None
    evidence(args.video, config, report["cycles"], args.out, standard)
    reconcile(report, orders, receipts)
    standard_template = {
        "revision": "",
        "image_sha256": "",
        "min_correlation": None,
        "max_mean_difference": None,
        "regions": {"anchor": [], "left": [], "right": []},
    }
    for name, data in (
        ("standard-template", standard_template),
        ("review-template", template),
        ("orders-template", order_template(report)),
        ("report", report),
    ):
        (args.out / f"{name}.json").write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    for w in report["cycles"]:
        peaks = {key: [e["peak_sec"] for e in w[key]] for key in ("patch", "scanner")}
        print(
            w["id"],
            peaks,
            "托盘峰值",
            w["tray"]["peak_sec"] if w["tray"] else None,
            w["assessment"]["disposition"],
        )
    if args.publish_port:
        publish(report, args)


if __name__ == "__main__":
    main()
