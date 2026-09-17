"""凭据脱敏测试。"""

import pytest

from shared.redact import is_redacted, redact_url_credentials


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("rtsp://admin:Passw0rd@192.168.1.20:554/stream1", "rtsp://***@192.168.1.20:554/stream1"),
        ("rtsp://admin@192.168.1.20/stream1", "rtsp://***@192.168.1.20/stream1"),
        ("http://user:pw@example.com:8080/a?b=1", "http://***@example.com:8080/a?b=1"),
    ],
)
def test_userinfo_is_removed(raw, expected):
    assert redact_url_credentials(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "rtsp://192.168.1.20:554/stream1",
        "http://localhost:8000",
        "0",
        "/dev/video0",
        "",
    ],
)
def test_values_without_credentials_pass_through(raw):
    assert redact_url_credentials(raw) == raw


def test_password_never_survives_redaction():
    assert "Passw0rd" not in redact_url_credentials("rtsp://admin:Passw0rd@10.0.0.5:554/s")


def test_is_redacted_detects_masked_values():
    assert is_redacted("rtsp://***@10.0.0.5:554/s") is True
    assert is_redacted("rtsp://admin:pw@10.0.0.5:554/s") is False
    assert is_redacted("") is False
