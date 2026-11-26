"""小工具: 时间, ID, 安全文本, 几何."""

from __future__ import annotations

import random
import re
import uuid
from datetime import datetime

_URL_CREDENTIALS = re.compile(r"(?P<scheme>[a-zA-Z][a-zA-Z0-9+.\-]*://)[^/\s@]+@")


def mask_text_credentials(text: str | None) -> str | None:
    """脱敏任意文本中的 URL 内嵌凭据 (异常/ffmpeg stderr 常回显完整 RTSP 地址).

 `failed to open rtsp://admin:secret@10.0.0.1/live` -> `failed to open rtsp://***@10.0.0.1/live`
 """
    if not text or "://" not in text:
        return text
    return _URL_CREDENTIALS.sub(r"\g<scheme>***@", text)


def now() -> datetime:
    return datetime.now()


def current_phase(at: datetime | None = None) -> str:
    """按本地钟点给帧打时段标签: 06:00-19:00 白天, 其余夜间 (与模拟器同一口径)."""
    hour = (at or now()).hour
    return "day" if 6 <= hour < 19 else "night"


def ts(value: datetime | None = None) -> str:
    return (value or now()).isoformat(timespec="milliseconds")


def parse_ts(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def new_frame_id() -> str:
    return "F" + uuid.uuid4().hex[:10]


def clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """两经纬度间的球面距离 (km), 用于清运路线估算."""
    from math import asin, cos, radians, sin, sqrt

    r = 6371.0
    dlat = radians(lat2 - lat1)
    dlng = radians(lng2 - lng1)
    a = sin(dlat / 2) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(dlng / 2) ** 2
    return 2 * r * asin(sqrt(a))


def p95(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, int(round(0.95 * (len(ordered) - 1))))
    return round(ordered[idx], 1)


def rng(seed: str) -> random.Random:
    """按站点 id 生成稳定随机源, 让同一站点的模拟结果可复现."""
    return random.Random(f"huitong::{seed}")


def mask_url_credentials(url: str | None) -> str | None:
    """脱敏 URL 内嵌凭据: `rtsp://user:pass@host:554/ch` -> `rtsp://***@host:554/ch`.

 RTSP/HTTP 地址常带用户名密码, 站点接口对外返回时必须剥掉,
 否则会向只有查看权限的角色泄漏摄像头凭据.
 """
    if not url or "://" not in url:
        return url
    scheme, rest = url.split("://", 1)
    authority, _, path = rest.partition("/")
    if "@" not in authority:
        return url
    host = authority.rsplit("@", 1)[1]
    return f"{scheme}://***@{host}" + ("/" + path if path else "")


def as_dict(obj: object) -> dict:
    """把 slots dataclass 转成 dict(slots 实例没有 __dict__)."""
    return {slot: getattr(obj, slot) for slot in getattr(type(obj), "__slots__", ())}
