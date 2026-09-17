"""MQTT 消息消费：订阅边缘端消息 → 持久化报警 → WebSocket 广播。"""

import asyncio
import json
import threading

import paho.mqtt.client as mqtt
from loguru import logger

from src.api.websocket_live import broadcast_to_station
from src.core.config import settings
from src.core.protocol import UNKNOWN_ALERT_CODE, normalize_alert_code

_mqtt_client: mqtt.Client | None = None
_mqtt_thread: threading.Thread | None = None
_stop_event = threading.Event()
_station_cache: dict[str, int | None] = {}
_STATION_CACHE_MAX = 200

# 重连退避：首次 1s，失败后翻倍，上限 60s
_RECONNECT_MIN_DELAY = 1.0
_RECONNECT_MAX_DELAY = 60.0


def _parse_topic(topic: str) -> tuple[str | None, str | None]:
    """解析 MQTT 主题，返回 (station_id, event_kind)。"""
    parts = topic.split("/")
    if len(parts) >= 3 and parts[0] == settings.MQTT_TOPIC_PREFIX:
        station_id = parts[1]
        event_kind = "/".join(parts[2:])
        return station_id, event_kind
    return None, None


async def _handle_alert(station_id: str, payload: dict) -> None:
    """将报警持久化到数据库并广播到前端。"""
    from sqlalchemy import or_, select

    from src.core.database import async_session_factory
    from src.models.alert import AlertEvent
    from src.models.station import Station

    alert_id = None
    persisted = False
    alert_type = normalize_alert_code(payload.get("alert_code"))
    if alert_type == UNKNOWN_ALERT_CODE:
        logger.warning(
            "报警代码不在 shared.AlertCode 中，按 UNKNOWN 入库: station={} raw={}",
            station_id,
            payload.get("alert_code"),
        )
    try:
        async with async_session_factory() as session:
            alert = AlertEvent(
                station_code=station_id,
                alert_type=alert_type,
                severity=payload.get("severity", "WARN"),
                message=payload.get("message", ""),
                step_index=payload.get("step_index", 0),
                video_url=payload.get("video_url", ""),
            )
            if station_id in _station_cache:
                cached_sid = _station_cache[station_id]
                if cached_sid is not None:
                    alert.station_id = cached_sid
            else:
                conditions = [
                    Station.edge_device_id == station_id,
                    Station.name == station_id,
                    Station.edge_device_id == f"edge-{station_id}",
                ]
                if station_id.isdigit():
                    conditions.append(Station.id == int(station_id))
                st_r = await session.execute(
                    select(Station).where(or_(*conditions)).limit(1),
                )
                station_row = st_r.scalar_one_or_none()
                if len(_station_cache) >= _STATION_CACHE_MAX:
                    _station_cache.clear()
                _station_cache[station_id] = station_row.id if station_row else None
                if station_row is not None:
                    alert.station_id = station_row.id
            session.add(alert)
            await session.commit()
            await session.refresh(alert)
            alert_id = alert.id
            persisted = True
            logger.info("报警已入库: id={} type={} station={}", alert.id, alert.alert_type, station_id)

            from src.services import notification_service
            notification_service.fire_and_forget_alert(
                alert_type=alert.alert_type,
                severity=alert.severity,
                message=alert.message,
                station_code=station_id,
                step_index=alert.step_index,
                alert_id=alert.id,
            )
    except Exception as e:
        logger.error("报警入库失败: station={} error={}", station_id, e)

    if persisted:
        await broadcast_to_station(station_id, {
            "type": "alert",
            "persisted": True,
            "alert": {
                "id": alert_id,
                "alert_type": alert_type,
                "severity": payload.get("severity", "WARN"),
                "message": payload.get("message", ""),
                "step_index": payload.get("step_index", 0),
                "station_id": station_id,
            },
        })
    else:
        logger.warning("报警未入库，跳过 WebSocket 广播: station={}", station_id)


async def _handle_step_record(station_id: str, payload: dict) -> None:
    """消费 step/complete 事件 → 写入 StepRecord（数据闭环核心）。"""
    from src.core.database import async_session_factory
    from src.services.edge_ingest_service import ingest_step_record

    try:
        async with async_session_factory() as session:
            await ingest_step_record(session, station_id, payload)
    except Exception as e:
        logger.error("步骤记录入库失败: station={} error={}", station_id, e)


async def _handle_step_video(station_id: str, payload: dict) -> None:
    """消费 step/video 事件 → 为步骤记录/报警回填 MinIO 视频 URL。"""
    from src.core.database import async_session_factory
    from src.services.edge_ingest_service import attach_step_video

    try:
        async with async_session_factory() as session:
            await attach_step_video(session, station_id, payload)
    except Exception as e:
        logger.error("视频 URL 回填失败: station={} error={}", station_id, e)


async def _validate_station(station_id: str) -> bool:
    """校验 station_id 是否已注册，未注册则拒绝处理。"""
    if station_id in _station_cache:
        return _station_cache[station_id] is not None
    from sqlalchemy import or_, select
    from src.core.database import async_session_factory
    from src.models.station import Station
    try:
        async with async_session_factory() as session:
            conditions = [
                Station.edge_device_id == station_id,
                Station.name == station_id,
                Station.edge_device_id == f"edge-{station_id}",
            ]
            if station_id.isdigit():
                conditions.append(Station.id == int(station_id))
            st_r = await session.execute(
                select(Station.id).where(or_(*conditions)).limit(1),
            )
            row = st_r.scalar_one_or_none()
            if len(_station_cache) >= _STATION_CACHE_MAX:
                _station_cache.clear()
            _station_cache[station_id] = row
            return row is not None
    except Exception as e:
        # fail-closed：数据库不可用时宁可丢弃，也不放行未经校验的工位消息
        logger.warning("校验 station_id 异常，按未注册处理: {} — {}", station_id, e)
        return False


async def _resolve_ws_station_ids(station_id: str) -> list[str]:
    """解析 MQTT station_id 对应的所有可能 WebSocket 标识（edge_device_id、name 等）。"""
    candidates = {station_id}
    from sqlalchemy import or_, select
    from src.core.database import async_session_factory
    from src.models.station import Station
    try:
        async with async_session_factory() as session:
            conditions = [
                Station.edge_device_id == station_id,
                Station.name == station_id,
                Station.edge_device_id == f"edge-{station_id}",
            ]
            if station_id.isdigit():
                conditions.append(Station.id == int(station_id))
            st_r = await session.execute(
                select(Station).where(or_(*conditions)).limit(1),
            )
            row = st_r.scalar_one_or_none()
            if row:
                if row.edge_device_id:
                    candidates.add(row.edge_device_id)
                if row.name:
                    candidates.add(row.name)
                candidates.add(str(row.id))
    except Exception as e:
        logger.debug("解析工位标识异常: {} — {}", station_id, e)
    return list(candidates)


async def _dispatch_message(station_id: str, event_kind: str, payload: dict) -> None:
    """根据事件类型分发处理逻辑，校验 station_id 合法性。"""
    if not all(c.isalnum() or c in ("-", "_") for c in station_id):
        logger.warning("MQTT 消息 station_id 含非法字符，已丢弃: {}", station_id)
        return
    if event_kind == "alert/raise":
        known = await _validate_station(station_id)
        if not known:
            logger.warning("MQTT 告警来自未注册工位 {}，已丢弃", station_id)
            return
        await _handle_alert(station_id, payload)
        return

    # 步骤记录入库（数据闭环）：先持久化，再照常转发到 WebSocket
    if event_kind == "step/complete":
        await _handle_step_record(station_id, payload)
    elif event_kind == "step/video":
        await _handle_step_video(station_id, payload)

    ws_ids = await _resolve_ws_station_ids(station_id)
    logger.debug("MQTT→WS 转发: station_id={} event={} ws_ids={}", station_id, event_kind, ws_ids)
    msg = {"topic": f"{settings.MQTT_TOPIC_PREFIX}/{station_id}/{event_kind}", "payload": payload}
    for ws_id in ws_ids:
        await broadcast_to_station(ws_id, msg)


def _build_client(loop: asyncio.AbstractEventLoop) -> mqtt.Client:
    def on_connect(client, userdata, flags, reason_code, properties=None):
        if reason_code == 0:
            client.subscribe(f"{settings.MQTT_TOPIC_PREFIX}/+/#")
            logger.info("MQTT 已订阅 {}/+/#", settings.MQTT_TOPIC_PREFIX)
        else:
            logger.error("MQTT 连接被拒绝: {}", reason_code)

    def on_disconnect(client, userdata, disconnect_flags, reason_code, properties=None):
        if _stop_event.is_set():
            return
        logger.warning("MQTT 连接断开（reason={}），将自动重连", reason_code)

    def on_message(client, userdata, msg):
        try:
            payload = json.loads(msg.payload.decode("utf-8"))
        except json.JSONDecodeError:
            payload = {"raw": msg.payload.decode("utf-8", errors="replace")}
        station_id, event_kind = _parse_topic(msg.topic)
        if not station_id or not event_kind:
            return
        asyncio.run_coroutine_threadsafe(
            _dispatch_message(station_id, event_kind, payload), loop,
        )

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_message = on_message
    # 连接建立过一次后由 paho 内部自动重连；此处约束其退避区间
    client.reconnect_delay_set(min_delay=int(_RECONNECT_MIN_DELAY), max_delay=int(_RECONNECT_MAX_DELAY))
    if settings.MQTT_USERNAME and settings.MQTT_PASSWORD:
        client.username_pw_set(settings.MQTT_USERNAME, settings.MQTT_PASSWORD)
    if settings.MQTT_TLS:
        # 未指定 CA 时使用系统信任库；内网自签证书必须显式提供 SOP_MQTT_TLS_CA。
        client.tls_set(ca_certs=settings.MQTT_TLS_CA or None)
        logger.info("MQTT 已启用 TLS (ca={})", settings.MQTT_TLS_CA or "system")
    return client


def _run_mqtt_loop(loop: asyncio.AbstractEventLoop) -> None:
    """维持 MQTT 消费，断线后按指数退避无限重连，直到收到停止信号。

    paho 的 ``loop_forever`` 只在首次连接成功后才会自动重连，首次 ``connect``
    抛异常会让线程直接退出 —— 那会导致服务端静默停止接收边缘数据，
    因此这里在外层再包一圈退避重试。
    """
    global _mqtt_client

    delay = _RECONNECT_MIN_DELAY
    while not _stop_event.is_set():
        client = _build_client(loop)
        _mqtt_client = client
        try:
            client.connect(settings.MQTT_BROKER_HOST, settings.MQTT_BROKER_PORT, 60)
            delay = _RECONNECT_MIN_DELAY
            client.loop_forever()
        except Exception as e:
            logger.error(
                "MQTT 连接异常: {}，{:.1f}s 后重试 {}:{}",
                e,
                delay,
                settings.MQTT_BROKER_HOST,
                settings.MQTT_BROKER_PORT,
            )
        finally:
            _mqtt_client = None

        if _stop_event.is_set():
            break
        # 被 stop 打断时 wait 立即返回，不必等满退避时间
        if _stop_event.wait(timeout=delay):
            break
        delay = min(delay * 2, _RECONNECT_MAX_DELAY)

    logger.info("MQTT 消费者线程已退出")


def start_mqtt_consumer_in_thread() -> threading.Thread:
    global _mqtt_thread

    _stop_event.clear()
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = asyncio.new_event_loop()
    t = threading.Thread(target=_run_mqtt_loop, args=(loop,), daemon=True, name="mqtt-consumer")
    t.start()
    _mqtt_thread = t
    logger.info("MQTT 消费者线程已启动")
    return t


def stop_mqtt_consumer() -> None:
    """置停止标志并断开 MQTT，使重连循环退出。"""
    global _mqtt_thread

    _stop_event.set()
    c = _mqtt_client
    if c is not None:
        try:
            c.disconnect()
        except Exception as e:
            logger.warning("MQTT 断开时异常: {}", e)
    th = _mqtt_thread
    if th is not None and th.is_alive():
        th.join(timeout=5.0)
    _mqtt_thread = None
