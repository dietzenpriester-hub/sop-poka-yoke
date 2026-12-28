"""用户认证"""

import asyncio
import os
import random
import time
from collections import defaultdict

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.database import get_db
from src.core.security import create_access_token
from src.models.user import UserAccount
from src.api.user import _verify_password

router = APIRouter()

_LOGIN_WINDOW = 300  # 5 分钟窗口
_MAX_ATTEMPTS = 10
_LOGIN_ATTEMPTS: dict[str, list[float]] = defaultdict(list)


_redis_client = None
_redis_disabled = False


def _login_redis():
    """仅在显式要求 Redis 限流时连接。连接失败则退回进程内计数。"""
    global _redis_client, _redis_disabled
    if os.environ.get("SOP_LOGIN_RATE_LIMIT_BACKEND") != "redis":
        return None
    if _redis_disabled:
        return None
    if _redis_client is not None:
        return _redis_client
    try:
        import redis

        client = redis.Redis.from_url(
            os.environ.get("SOP_REDIS_URL", "redis://localhost:6379/0"),
            socket_connect_timeout=0.2,
        )
        client.ping()
    except Exception:
        _redis_disabled = True
        return None
    _redis_client = client
    return client


def _check_rate_limit(client_ip: str) -> None:
    """仅根据历史失败次数检查；成功登录后由 login 清空该 IP 记录。"""
    client = _login_redis()
    if client is not None:
        count = int(client.get(f"sop:login:{client_ip}") or 0)
        if count >= _MAX_ATTEMPTS:
            raise HTTPException(status_code=429, detail="登录尝试过于频繁，请稍后再试")
        return
    now = time.monotonic()
    attempts = _LOGIN_ATTEMPTS[client_ip]
    _LOGIN_ATTEMPTS[client_ip] = [t for t in attempts if now - t < _LOGIN_WINDOW]
    if len(_LOGIN_ATTEMPTS[client_ip]) >= _MAX_ATTEMPTS:
        raise HTTPException(status_code=429, detail="登录尝试过于频繁，请稍后再试")


def _record_login_failure(client_ip: str) -> None:
    client = _login_redis()
    if client is not None:
        key = f"sop:login:{client_ip}"
        client.incr(key)
        client.expire(key, _LOGIN_WINDOW)
        return
    _LOGIN_ATTEMPTS[client_ip].append(time.monotonic())


def _clear_login_failures(client_ip: str) -> None:
    client = _login_redis()
    if client is not None:
        client.delete(f"sop:login:{client_ip}")
    _LOGIN_ATTEMPTS.pop(client_ip, None)


class LoginRequest(BaseModel):
    username: str
    password: str


@router.post("/login")
async def login(req: LoginRequest, request: Request, db: AsyncSession = Depends(get_db)):
    client_ip = request.client.host if request.client else "unknown"
    _check_rate_limit(client_ip)
    result = await db.execute(select(UserAccount).where(UserAccount.username == req.username))
    user = result.scalar_one_or_none()
    if not user or not _verify_password(req.password, user.password_hash):
        _record_login_failure(client_ip)
        await asyncio.sleep(0.3 + random.random() * 0.5)
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    _clear_login_failures(client_ip)
    scope = user.station_scope if isinstance(user.station_scope, list) else None
    token = create_access_token(user_id=user.id, role=user.role, station_scope=scope)
    return {"access_token": token, "token_type": "bearer"}
