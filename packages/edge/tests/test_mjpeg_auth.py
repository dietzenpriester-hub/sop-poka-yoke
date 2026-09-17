"""MJPEG 取流鉴权测试：票据、默认绑定与并发上限。"""

from shared.command_auth import issue_ticket

from src.comm.mjpeg_server import TICKET_SCOPE, MJPEGServer

SECRET = "test-edge-secret"


def test_defaults_to_loopback_binding():
    assert MJPEGServer().host == "127.0.0.1"


def test_no_wildcard_cors_by_default():
    assert MJPEGServer().allow_origin == ""


def test_valid_ticket_is_authorized():
    server = MJPEGServer(secret=SECRET)
    assert server.authorize(issue_ticket(SECRET, TICKET_SCOPE)) is True


def test_missing_and_invalid_tickets_are_rejected():
    server = MJPEGServer(secret=SECRET)
    assert server.authorize("") is False
    assert server.authorize("bogus.ticket.value") is False


def test_ticket_from_other_scope_is_rejected():
    server = MJPEGServer(secret=SECRET)
    assert server.authorize(issue_ticket(SECRET, "some-other-scope")) is False


def test_server_without_secret_denies_everything():
    server = MJPEGServer(secret="")
    assert server.authorize(issue_ticket(SECRET, TICKET_SCOPE)) is False


def test_client_slots_are_capped_and_released():
    server = MJPEGServer(secret=SECRET, max_clients=2)
    assert server._acquire_client_slot() is True
    assert server._acquire_client_slot() is True
    assert server._acquire_client_slot() is False
    server._release_client_slot()
    assert server._acquire_client_slot() is True
