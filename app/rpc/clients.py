"""gRPC 客户端：实现本地 Protocol 签名，RPC 失败自动降级到本地实现。

每个 client 都接受一个 local（原有进程内实现）作为 fallback：
  - 未配置服务地址时直接返回 local（零开销）
  - 配置了地址但调用失败时记 last_error 并用 local 完成本次调用
Pipeline / DispatchService 侧无需 try/except，调用方式完全不变。
"""
from __future__ import annotations

import logging
import threading
from typing import Any

from app.core.config import settings
from app.rpc import codec

logger = logging.getLogger(__name__)

_JUDGMENT = "judgment"
_EDGE = "edge"
_PLANNER = "planner"


def _configured(service: str) -> str:
    return {
        _JUDGMENT: settings.rpc_judgment_url,
        _EDGE: settings.rpc_edge_url,
        _PLANNER: settings.rpc_planner_url,
    }.get(service, "").strip()


class _BaseClient:
    service = ""

    def __init__(self, local: Any) -> None:
        self.local = local
        self.last_error: str | None = None
        self.calls = 0
        self.failures = 0
        # gRPC channel 承载 TCP + HTTP/2 连接，必须复用；每次新建会让每帧都重新握手
        self._channel: Any = None
        self._address: str = ""
        self._stub_cache: Any = None
        self._channel_lock = threading.Lock()
        # 熔断器状态: 服务宕掉时每次调用都要先白等一个 rpc_timeout 才降级本地,
        # 延迟翻倍且永远治不好; 连续失败达到阈值后直接短路走本地
        self._consecutive_failures = 0
        self._open_until = 0.0
        self._probe_inflight = False
        self._circuit_lock = threading.Lock()

    def remote_blocked(self) -> bool:
        """熔断断开期间(或已有半开探测在飞)返回 True -- 调用方应直接走本地实现."""
        import time

        with self._circuit_lock:
            if not self._open_until:
                return False
            now = time.monotonic()
            if now < self._open_until:
                return True
            if self._probe_inflight:
                return True
            self._probe_inflight = True
            return False

    def report_success(self) -> None:
        with self._circuit_lock:
            self._consecutive_failures = 0
            self._open_until = 0.0
            self._probe_inflight = False

    @property
    def circuit_open(self) -> bool:
        import time

        return bool(self._open_until and time.monotonic() < self._open_until)

    @property
    def name(self) -> str:
        # 未启用 RPC 时保持底层实现名（client 完全透明，现有测试与答辩默认路径不变）；
        # 启用后以 rpc-* 标识，便于 /overview /reviewer 在控制台上看出走的是远程服务。
        if self.enabled:
            return f"rpc-{self.service}"
        return getattr(self.local, "name", type(self.local).__name__)

    @property
    def enabled(self) -> bool:
        return bool(_configured(self.service))

    def _get_stub(self) -> Any:
        """懒建并复用 channel/stub；仅当配置地址变化时才重建（服务恢复后同一 channel 会自动重连）。

        双重检查锁：模拟器线程与 API 线程池可能同时首次触发，避免建出两个 channel 泄漏一个。
        """
        address = _configured(self.service)
        if not address:
            raise RuntimeError(f"RPC {self.service} 未配置地址")
        if self._channel is not None and self._address == address:
            return self._stub_cache
        with self._channel_lock:
            # 拿到锁后再查一次，防止等锁期间已被别的线程建好
            if self._channel is None or self._address != address:
                import grpc
                from app.rpc.generated import huitong_pb2_grpc as rpc_pb_grpc

                if self._channel is not None:
                    self._channel.close()
                max_bytes = max(1, settings.rpc_max_message_mb) * 1024 * 1024
                options = (
                    ("grpc.max_send_message_length", max_bytes),
                    ("grpc.max_receive_message_length", max_bytes),
                )
                self._channel = grpc.insecure_channel(address, options=options)
                self._address = address
                self._stub_cache = {
                    _JUDGMENT: rpc_pb_grpc.JudgmentServiceStub,
                    _EDGE: rpc_pb_grpc.EdgeNodeServiceStub,
                    _PLANNER: rpc_pb_grpc.PlannerServiceStub,
                }[self.service](self._channel)
            return self._stub_cache

    def _degrade(self, exc: Exception) -> None:
        import time

        self.failures += 1
        self.last_error = f"{type(exc).__name__}: {exc}"
        with self._circuit_lock:
            self._probe_inflight = False
            self._consecutive_failures += 1
            if self._consecutive_failures >= settings.rpc_circuit_failures:
                self._open_until = time.monotonic() + settings.rpc_circuit_cooldown
        logger.warning("RPC %s 调用失败，降级本地实现：%s", self.service, self.last_error)

    def describe(self) -> dict[str, Any]:
        return {
            "rpc": self.enabled,
            "address": _configured(self.service) or None,
            "calls": self.calls,
            "failures": self.failures,
            "last_error": self.last_error,
            "circuit_open": self.circuit_open,
            "consecutive_failures": self._consecutive_failures,
            "fallback": getattr(self.local, "name", type(self.local).__name__),
        }


class GrpcReviewer(_BaseClient):
    """实现 Reviewer Protocol；review() 的入参与返回和本地 AgentReviewer 完全一致。"""

    service = _JUDGMENT

    def review(self, request: Any) -> Any:
        if not self.enabled or self.remote_blocked():
            return self.local.review(request)
        self.calls += 1
        try:
            reply = self._get_stub().Review(
                codec.wrap(request), timeout=settings.rpc_timeout
            )
            self.report_success()
            from app.core.contracts import ReviewVerdict

            return codec.restore(ReviewVerdict, codec.unwrap(reply))
        except Exception as exc:  # noqa: BLE001 - 任何 RPC 异常都降级
            self._degrade(exc)
            return self.local.review(request)

    @property
    def available(self) -> bool:
        return True

    def describe(self) -> dict[str, Any]:
        out = super().describe()
        inner = getattr(self.local, "describe", None)
        out["local"] = inner() if callable(inner) else None
        return out


class GrpcVerifier(_BaseClient):
    """实现 DispositionVerifier Protocol（VLM 图文核销那一支）。"""

    service = _JUDGMENT

    def verify(self, request: Any) -> Any:
        if not self.enabled or self.remote_blocked():
            return self.local.verify(request)
        self.calls += 1
        try:
            reply = self._get_stub().VerifyDisposal(
                codec.wrap(request), timeout=settings.rpc_timeout
            )
            self.report_success()
            from app.core.contracts import VerifyOutcome

            return codec.restore(VerifyOutcome, codec.unwrap(reply))
        except Exception as exc:  # noqa: BLE001
            self._degrade(exc)
            return self.local.verify(request)

    @property
    def available(self) -> bool:
        return True

    def describe(self) -> dict[str, Any]:
        out = super().describe()
        inner = getattr(self.local, "describe", None)
        out["local"] = inner() if callable(inner) else None
        return out


class GrpcEdgeNode(_BaseClient):
    """EdgeNode 的 gRPC 代理：帧推理 / 补传 / 在线状态 / 统计都走远程边缘节点。"""

    service = _EDGE

    def __init__(self, local: Any) -> None:
        super().__init__(local)
        self.tracker = getattr(local, "tracker", None)

    def _call(self, method: str, payload: Any, cls: type | None = None, list_cls: type | None = None) -> Any:
        if not self.enabled or self.remote_blocked():
            return None  # 由各方法自行调 local
        self.calls += 1
        try:
            reply = getattr(self._get_stub(), method)(
                codec.wrap(payload), timeout=settings.rpc_timeout
            )
            self.report_success()
            data = codec.unwrap(reply)
            if list_cls is not None:
                return codec.restore_list(list_cls, data)
            if cls is not None:
                return codec.restore(cls, data)
            return data
        except Exception as exc:  # noqa: BLE001
            self._degrade(exc)
            return None

    def infer(self, frame: Any) -> Any:
        if not self.enabled or self.remote_blocked():
            return self.local.infer(frame)
        self.calls += 1
        try:
            reply = self._get_stub().Infer(
                codec.frame_to_msg(frame), timeout=settings.rpc_timeout
            )
            self.report_success()
            return codec.msg_to_result(reply)
        except Exception as exc:  # noqa: BLE001
            self._degrade(exc)
            return self.local.infer(frame)

    def flush(self, station_id: str) -> list[Any]:
        from app.core.contracts import EdgeResult

        result = self._call("Flush", {"station_id": station_id}, list_cls=EdgeResult)
        return result if result is not None else self.local.flush(station_id)

    def set_online(self, station_id: str, online: bool) -> None:
        result = self._call(
            "SetOnline", {"station_id": station_id, "online": online}
        )
        if result is None:
            self.local.set_online(station_id, online)

    def status(self, station_ids: list[str]) -> dict[str, Any]:
        result = self._call("Status", {"station_ids": station_ids})
        return result if result is not None else self.local.status(station_ids)

    def state_of(self, station_id: str) -> dict[str, Any]:
        # 未启用 RPC 时原样透传（backlog 是 deque，现有测试会检查 maxlen）
        if not self.enabled or self.remote_blocked():
            return self.local.state_of(station_id)
        # 启用后 Pipeline.ingest_frame 只读 ["online"]；用 Status RPC 提供同一视图
        result = self._call("Status", {"station_ids": [station_id]})
        if result is None:
            return self.local.state_of(station_id)
        state = result.get(station_id) or {}
        return {"online": state.get("online", True), "backlog": state.get("backlog", 0)}

    def reset(self) -> None:
        if not self.enabled or self.remote_blocked():
            self.local.reset()
            return
        self.calls += 1
        try:
            from app.rpc.generated import huitong_pb2 as pb

            self._get_stub().Reset(pb.Empty(), timeout=settings.rpc_timeout)
            self.report_success()
        except Exception as exc:  # noqa: BLE001
            self._degrade(exc)
            self.local.reset()


class GrpcRoutePlanner(_BaseClient):
    """实现 RoutePlanner Protocol；OR-Tools 求解放到独立服务，超时降级本地求解。"""

    service = _PLANNER

    def plan(self, predictions: list[Any], stations: dict[str, Any]) -> Any:
        if not self.enabled or self.remote_blocked():
            return self.local.plan(predictions, stations)
        self.calls += 1
        try:
            reply = self._get_stub().Plan(
                codec.wrap({"predictions": predictions, "stations": stations}),
                timeout=settings.rpc_timeout,
            )
            self.report_success()
            from app.core.contracts import RoutePlan

            return codec.restore(RoutePlan, codec.unwrap(reply))
        except Exception as exc:  # noqa: BLE001
            self._degrade(exc)
            return self.local.plan(predictions, stations)
