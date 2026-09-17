"""MQTT 发布的实时与可靠模式。"""

from unittest.mock import MagicMock, patch

from src.comm.mqtt_client import MQTTClient


@patch("src.comm.mqtt_client.mqtt.Client")
def test_default_publish_does_not_wait_in_calling_thread(mock_client_cls):
    inner = MagicMock()
    info = MagicMock(rc=0)
    inner.publish.return_value = info
    mock_client_cls.return_value = inner
    client = MQTTClient()

    assert client.publish("sop/test/status", {"ok": True}) is True
    inner.publish.assert_called_once()
    info.wait_for_publish.assert_not_called()


@patch("src.comm.mqtt_client.mqtt.Client")
def test_reliable_publish_waits_for_qos_ack(mock_client_cls):
    inner = MagicMock()
    info = MagicMock(rc=0)
    info.is_published.return_value = True
    inner.publish.return_value = info
    mock_client_cls.return_value = inner
    client = MQTTClient()

    assert client.publish("sop/test/step", {"ok": True}, qos=1, wait=True, timeout=2.0) is True
    inner.publish.assert_called_once_with("sop/test/step", b'{"ok": true}', qos=1)
    info.wait_for_publish.assert_called_once_with(timeout=2.0)
