"""边缘观察转换保留可信产品身份，不得从跟踪号推断产品编号。"""

from src.engine.workflow_observer import detections_to_observe_event


def test_observer_keeps_trusted_product_id_and_ignores_track_as_product():
    event = detections_to_observe_event(
        [
            {
                "track_id": 42,
                "center": [0.2, 0.4],
                "product_id": "SN-TRUSTED",
                "product_identity": "confirmed",
            }
        ],
        frame_shape=(100, 100),
        identity={
            "run_id": "r1",
            "attempt_id": "a1",
            "station_code": "FIX-1",
            "workorder_id": 1,
        },
        source_id="sim-fix",
        sequence=1,
        captured_at=1.0,
        received_at=1.0,
    )
    instance = event["instances"][0]
    assert instance["track_id"] == 42
    assert instance["product_id"] == "SN-TRUSTED"
    assert instance["instance_id"] != "SN-TRUSTED"

    inferred = detections_to_observe_event(
        [{"track_id": 42, "center": [0.2, 0.4]}],
        frame_shape=(100, 100),
        identity={
            "run_id": "r1",
            "attempt_id": "a1",
            "station_code": "FIX-1",
            "workorder_id": 1,
        },
        source_id="sim-fix",
        sequence=2,
        captured_at=1.1,
        received_at=1.1,
    )
    assert inferred["instances"][0].get("product_id") in (None, "")
    assert inferred["instances"][0]["track_id"] == 42
