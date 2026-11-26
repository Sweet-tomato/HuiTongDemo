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
