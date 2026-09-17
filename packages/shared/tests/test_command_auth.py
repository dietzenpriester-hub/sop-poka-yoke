"""控制面消息认证测试：签名、时效、重放与票据。"""

import pytest

from shared.command_auth import (
    CommandAuthError,
    ReplayGuard,
    issue_ticket,
    sign_command,
    verify_command,
    verify_ticket,
)

SECRET = "test-edge-secret"


def test_signed_command_passes_verification():
    signed = sign_command(SECRET, {"command": "override", "reason": "人工放行"})
    assert verify_command(SECRET, signed)["command"] == "override"


def test_unsigned_command_is_rejected():
    with pytest.raises(CommandAuthError, match="缺少签名"):
        verify_command(SECRET, {"command": "override"})


def test_tampered_payload_is_rejected():
    signed = sign_command(SECRET, {"command": "override", "reason": "人工放行"})
    signed["command"] = "reset"
    with pytest.raises(CommandAuthError, match="签名不匹配"):
        verify_command(SECRET, signed)


def test_wrong_secret_is_rejected():
    signed = sign_command(SECRET, {"command": "reset"})
    with pytest.raises(CommandAuthError, match="签名不匹配"):
        verify_command("another-secret", signed)


def test_field_order_does_not_affect_signature():
    signed = sign_command(SECRET, {"command": "reset", "station_id": "ST-01"})
    reordered = dict(reversed(list(signed.items())))
    assert verify_command(SECRET, reordered)["command"] == "reset"


def test_expired_command_is_rejected():
    signed = sign_command(SECRET, {"command": "reset"}, ttl_seconds=1.0, now=1000.0)
    with pytest.raises(CommandAuthError, match="已过期"):
        verify_command(SECRET, signed, now=1002.0)


def test_command_issued_in_far_future_is_rejected():
    signed = sign_command(SECRET, {"command": "reset"}, now=2000.0)
    with pytest.raises(CommandAuthError, match="签发时间超前"):
        verify_command(SECRET, signed, now=1000.0)


def test_replayed_command_is_rejected():
    guard = ReplayGuard()
    signed = sign_command(SECRET, {"command": "override"})
    verify_command(SECRET, signed, guard=guard)
    with pytest.raises(CommandAuthError, match="重放"):
        verify_command(SECRET, signed, guard=guard)


def test_replay_guard_drops_expired_entries():
    guard = ReplayGuard()
    guard.check_and_remember("cmd-1", expires_at=1005.0, now=1000.0)
    # 过期后同一 command_id 不再占位，但签名本身也已失效，不构成放行路径。
    guard.check_and_remember("cmd-1", expires_at=1015.0, now=1010.0)


def test_empty_secret_refuses_to_sign_or_verify():
    with pytest.raises(CommandAuthError):
        sign_command("", {"command": "reset"})
    with pytest.raises(CommandAuthError):
        verify_command("", {"command": "reset", "signature": "x"})


def test_ticket_roundtrip():
    ticket = issue_ticket(SECRET, "mjpeg-stream")
    verify_ticket(SECRET, ticket, "mjpeg-stream")


def test_ticket_scope_is_bound():
    ticket = issue_ticket(SECRET, "mjpeg-stream")
    with pytest.raises(CommandAuthError, match="签名不匹配"):
        verify_ticket(SECRET, ticket, "other-scope")


def test_expired_ticket_is_rejected():
    ticket = issue_ticket(SECRET, "mjpeg-stream", ttl_seconds=1.0, now=1000.0)
    with pytest.raises(CommandAuthError, match="已过期"):
        verify_ticket(SECRET, ticket, "mjpeg-stream", now=1002.0)


@pytest.mark.parametrize("bad", ["", "abc", "1.2", "1.2.3.4"])
def test_malformed_ticket_is_rejected(bad):
    with pytest.raises(CommandAuthError):
        verify_ticket(SECRET, bad, "mjpeg-stream")
