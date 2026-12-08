"""dataclass (app/core/contracts.py) <-> JSON 信封的双向序列化。

JSON 会丢掉 datetime / tuple / 嵌套 dataclass 的类型信息，decode 后用
restore() 按 dataclass 的类型注解递归复原。这样 contracts.py 加字段时
这里自动跟上，不需要同步维护字段表。
"""
from __future__ import annotations

import json
from dataclasses import asdict, fields, is_dataclass
from datetime import date, datetime
from types import UnionType
from typing import Any, Union, get_args, get_origin, get_type_hints


def _default(obj: Any) -> Any:
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if is_dataclass(obj) and not isinstance(obj, type):
        return asdict(obj)
    raise TypeError(f"not JSON serializable: {type(obj).__name__}")


def encode(value: Any) -> str:
    """Python 对象 -> JSON 字符串（proto JsonRequest.payload）。"""
    return json.dumps(value, ensure_ascii=False, default=_default)


def decode(payload: str) -> Any:
    return json.loads(payload) if payload else None


def _coerce(value: Any, annotation: Any) -> Any:
    if value is None:
        return None
    origin = get_origin(annotation)
    args = get_args(annotation)
    # X | None（types.UnionType）与 Optional[X]（typing.Union）
    if origin in (UnionType, Union):
        for arg in args:
            if arg is type(None):
                continue
            try:
                return _coerce(value, arg)
            except (ValueError, TypeError):
                continue
        return value
    if annotation is datetime and isinstance(value, str):
        return datetime.fromisoformat(value)
    if annotation is date and isinstance(value, str):
        return date.fromisoformat(value)
    if is_dataclass(annotation) and isinstance(annotation, type) and isinstance(value, dict):
        return restore(annotation, value)
    if origin in (list, tuple) and isinstance(value, (list, tuple)):
        item_type = args[0] if args else Any
        items = [_coerce(v, item_type) for v in value]
        return tuple(items) if origin is tuple else items
    return value


def restore(cls: type, data: Any) -> Any:
    """dict -> dataclass 实例，按类型注解递归复原 datetime / tuple / 嵌套 dataclass。"""
    if data is None or isinstance(data, cls):
        return data
    if not isinstance(data, dict):
        raise TypeError(f"cannot restore {cls.__name__} from {type(data).__name__}")
    hints = get_type_hints(cls)
    kwargs: dict[str, Any] = {}
    for f in fields(cls):
        if f.name in data:
            kwargs[f.name] = _coerce(data[f.name], hints.get(f.name, Any))
    return cls(**kwargs)


def restore_list(cls: type, data: Any) -> list[Any]:
    return [restore(cls, item) for item in (data or [])]


def wrap(value: Any) -> Any:
    """把 dataclass / dict 包装成 generated JsonRequest。"""
    from app.rpc.generated import huitong_pb2 as pb

    return pb.JsonRequest(payload=encode(value))


def unwrap(reply: Any) -> Any:
    return decode(reply.payload)


# ---- Infer 热路径：FramePacket/EdgeResult <-> 强类型 proto message ----
# ts 用 ISO 8601 字符串；图片在线上传输的是原始字节（客户端解码 image_b64），
# 服务端回填时重新编码成 base64 以匹配 FramePacket 契约。

def _pb():
    from app.rpc.generated import huitong_pb2 as pb
    return pb


def frame_to_msg(frame: Any) -> Any:
    import base64
    pb = _pb()
    msg = pb.FramePacketMsg(
        station_id=frame.station_id,
        ts=frame.ts.isoformat() if hasattr(frame.ts, "isoformat") else str(frame.ts),
        frame_id=frame.frame_id or "",
        width=int(frame.width),
        height=int(frame.height),
        phase=frame.phase or "",
        source=frame.source or "camera",
        forced_events=list(frame.forced_events or ()),
        meta_json=encode(frame.meta or {}),
    )
    if frame.fill_ratio is not None:
        msg.fill_ratio = float(frame.fill_ratio)
    if frame.image_b64:
        msg.image = base64.b64decode(frame.image_b64)
    elif getattr(frame, "image", None) is not None:
        # RTSP 直通帧只有 ndarray、没有 base64; 跨进程必须编码成图片字节,
        # 否则对端收到空 image, 会静默退回数字孪生 (画面丢失但不报错).
        msg.image = _encode_jpeg(frame.image)
    return msg


def _encode_jpeg(image: Any, quality: int = 90) -> bytes:
    """把 BGR ndarray 编码成 JPEG; 仅 RPC 跨进程路径需要, 本进程链路不走这里."""
    import cv2

    ok, buf = cv2.imencode(".jpg", image, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
    return buf.tobytes() if ok else b""


def msg_to_frame(msg: Any) -> Any:
    import base64
    from datetime import datetime

    from app.core.contracts import FramePacket

    return FramePacket(
        station_id=msg.station_id,
        ts=datetime.fromisoformat(msg.ts),
        frame_id=msg.frame_id,
        width=msg.width,
        height=msg.height,
        fill_ratio=msg.fill_ratio if msg.HasField("fill_ratio") else None,
        phase=msg.phase,
        source=msg.source,
        image_b64=base64.b64encode(msg.image).decode("ascii") if msg.image else None,
        forced_events=tuple(msg.forced_events),
        meta=decode(msg.meta_json) or {},
    )


def detection_to_msg(det: Any) -> Any:
    pb = _pb()
    msg = pb.DetectionMsg(
        class_key=det.class_key,
        confidence=float(det.confidence),
        bbox=[float(v) for v in (det.bbox or ())],
        model=det.model or "",
        latency_ms=float(det.latency_ms or 0.0),
    )
    if det.track_id is not None:
        msg.track_id = int(det.track_id)
    for name in ("bin_color", "bin_type", "bin_type_name", "related_bin_type", "related_bin_type_name"):
        value = getattr(det, name, None)
        if value is not None:
            setattr(msg, name, str(value))
    return msg


def msg_to_detection(msg: Any) -> Any:
    from app.core.contracts import Detection

    kwargs = dict(
        class_key=msg.class_key,
        confidence=float(msg.confidence),
        bbox=tuple(float(v) for v in msg.bbox) or (0.0, 0.0, 0.0, 0.0),
        model=msg.model or "yolov8n-int8",
        latency_ms=float(msg.latency_ms),
    )
    if msg.HasField("track_id"):
        kwargs["track_id"] = int(msg.track_id)
    for name in ("bin_color", "bin_type", "bin_type_name", "related_bin_type", "related_bin_type_name"):
        if msg.HasField(name):
            kwargs[name] = getattr(msg, name)
    return Detection(**kwargs)


def result_to_msg(result: Any) -> Any:
    pb = _pb()
    return pb.EdgeResultMsg(
        station_id=result.station_id,
        frame_id=result.frame_id or "",
        ts=result.ts.isoformat() if hasattr(result.ts, "isoformat") else str(result.ts),
        detections=[detection_to_msg(d) for d in (result.detections or [])],
        infer_ms=float(result.infer_ms or 0.0),
        model=result.model or "",
        cached=bool(result.cached),
    )


def msg_to_result(msg: Any) -> Any:
    from datetime import datetime

    from app.core.contracts import EdgeResult

    return EdgeResult(
        station_id=msg.station_id,
        frame_id=msg.frame_id,
        ts=datetime.fromisoformat(msg.ts),
        detections=[msg_to_detection(d) for d in msg.detections],
        infer_ms=float(msg.infer_ms),
        model=msg.model,
        cached=bool(msg.cached),
    )
