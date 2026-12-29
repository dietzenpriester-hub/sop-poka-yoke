"""仅供本地链路自检：以样例几何和显式测试身份生成非现场标定，禁止用于业务。"""

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import cv2

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "packages"))
from shared.workflow.schema import compile_station, geometry_hash  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("config", "video", "model", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--station", required=True)
    args = parser.parse_args()
    document = json.loads(args.config.read_text())
    station = next(
        s for s in document["station_profiles"] if s["station_code"] == args.station
    )
    cap = cv2.VideoCapture(str(args.video.resolve()))
    ok, frame = cap.read()
    count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    cap.release()
    if not ok:
        raise ValueError("无法读取底图")
    station.update(source="offline-check", camera_id="offline-check")
    station["calibration"] = dict(
        station_code=args.station,
        source=station["source"],
        source_id=station["source"],
        camera_id=station["camera_id"],
        revision="sample-geometry-only",
        slots=station["slots"],
        frame_width=frame.shape[1],
        frame_height=frame.shape[0],
        image_sha256=hashlib.sha256(cv2.imencode(".png", frame)[1]).hexdigest(),
        calibrated_by="offline-test",
        calibrated_at=datetime.now(timezone.utc).isoformat(),
        slot_geometry_hash=geometry_hash(station),
    )
    snapshot = compile_station(document, args.station)
    inspections = [
        s["step_id"]
        for s in document["process"]["steps"]
        if s["capability"] == "inspect"
    ]
    document["shadow"] = dict(
        recording_id=hashlib.sha256(args.video.read_bytes()).hexdigest(),
        stride=10,
        identity=dict(
            workorder_id=1,
            work_order_sn="OFFLINE-TEST",
            station_code=args.station,
            run_id=uuid4().hex,
            attempt_id=uuid4().hex,
            template_revision=snapshot["config_revision"],
        ),
        detector=dict(
            path=str(args.model.resolve()),
            legacy_coco=True,
            model_version="legacy-"
            + hashlib.sha256(args.model.read_bytes()).hexdigest()[:12],
            model_sha256=hashlib.sha256(args.model.read_bytes()).hexdigest(),
        ),
        checkpoints={str(count - 1): inspections[0]} if len(inspections) == 1 else {},
    )
    with args.output.open("x") as fp:
        json.dump(document, fp)


if __name__ == "__main__":
    main()
