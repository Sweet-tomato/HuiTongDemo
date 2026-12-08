"""感知层: RTSP/本地视频拉流, 抽帧, 断流重连."""

from __future__ import annotations

import base64
import io
import os
import sys
import time
from datetime import datetime, timedelta

import cv2
import numpy as np
import pytest
from PIL import Image

from app.core.config import settings
from app.perception.rtsp import (
    StreamConfig,
    StreamManager,
    StreamStats,
    StreamWorker,
    _Capture,
)


@pytest.fixture(autouse=True)
def _clear_media_caches():
    from app.media import ffmpeg

    ffmpeg.clear_caches()
    yield
    ffmpeg.clear_caches()


def wait_until(predicate, timeout: float = 5.0, interval: float = 0.02) -> bool:
    """轮询等待条件成立，避免固定 sleep 在慢速 CI 上抖动。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


def make_video(path: str, frames: int = 40, fps: float = 10.0) -> str:
    writer = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"mp4v"), fps, (160, 120))
    for i in range(frames):
        frame = np.zeros((120, 160, 3), np.uint8)
        frame[:, :, 0] = (i * 6) % 255
        cv2.putText(frame, str(i), (60, 70), cv2.FONT_HERSHEY_SIMPLEX, 1, (255, 255, 255), 2)
        writer.write(frame)
    writer.release()
    assert os.path.getsize(path) > 1000
    return path


@pytest.fixture()
def video(tmp_path):
    return make_video(str(tmp_path / "sample.mp4"))


def test_file_source_reads_and_loops(video):
    cap = _Capture(video, loop=True)
    frames = 0
    for _ in range(50):  # 超过视频总帧数, 验证循环
        frame = cap.read(cv2)
        if frame is not None:
            frames += 1
    cap.release()
    assert frames == 50


def test_worker_emits_jpeg_frames(video):
    received: list[tuple[str, str]] = []

    def on_frame(station_id, image_b64, ts):
        received.append((station_id, image_b64))

    worker = StreamWorker(
        StreamConfig(station_id="ST-A", url=video, target_fps=10, loop=True),
        on_frame,
    )
    worker.start()
    try:
        assert wait_until(lambda: worker.stats.frames >= 3), (
            f"应至少抽到 3 帧，实际 {worker.stats.frames}"
        )
    finally:
        worker.stop()

    assert received and received[0][0] == "ST-A"
    payload = received[0][1]
    assert payload.startswith("data:image/jpeg;base64,")
    image = Image.open(io.BytesIO(base64.b64decode(payload.split(",", 1)[1])))
    assert image.size == (160, 120)
    assert worker.stats.state == "stopped"


def test_worker_reconnects_then_runs(video, monkeypatch):
    attempts = {"n": 0}
    real_capture = _Capture

    def flaky(url, loop):
        attempts["n"] += 1
        if attempts["n"] <= 2:
            raise RuntimeError("连接被拒绝")
        return real_capture(url, loop)

    monkeypatch.setattr(settings, "rtsp_reconnect_seconds", 0.05)
    worker = StreamWorker(
        StreamConfig(station_id="ST-B", url=video, target_fps=20, loop=True),
        lambda *args: None,
        capture_factory=flaky,
    )
    worker.start()
    try:
        assert wait_until(lambda: worker.stats.frames >= 1 and attempts["n"] >= 3)
    finally:
        worker.stop()

    assert worker.stats.reconnects >= 2
    assert attempts["n"] >= 3
    assert worker.stats.frames >= 1


def test_stream_manager_start_stop_status(api, video):
    ctx = api.app.state.ctx
    manager: StreamManager = ctx.streams

    started = manager.start("ST-A", url=video)
    assert started["state"] in ("connecting", "running")
    try:
        assert wait_until(lambda: manager.workers["ST-A"].stats.frames >= 1)
        status = api.get("/api/v1/streams").json()
        row = next(s for s in status["stations"] if s["station_id"] == "ST-A")
        assert row["rtsp_url"] == video
        assert row["frames"] >= 1
        assert row["last_frame_age_seconds"] is not None
        assert "queue_wait_ms" in row and "stalled" in row
        assert (row["frame_width"], row["frame_height"]) == (160, 120)
        assert status["active_streams"] >= 1
    finally:
        stopped = manager.stop("ST-A")
    assert stopped["state"] == "stopped"
    assert manager.status()["source"] in ("sim", "rtsp")


def test_stream_status_separates_transport_and_decode_backend(api):
    ctx = api.app.state.ctx
    manager: StreamManager = ctx.streams
    # 清空遗留 worker，确保 decode_backend 走可预测的回退分支
    manager.stop_all()

    original = settings.rtsp_transport
    settings.rtsp_transport = "udp"
    try:
        data = api.get("/api/v1/streams").json()
        # transport 是真正的 RTSP 传输方式，decode_backend 是解码后端，二者不再混淆
        assert data["transport"] == "udp"
        assert data["decode_backend"] in {"ffmpeg", "opencv"}
    finally:
        settings.rtsp_transport = original


def test_stream_api_requires_url(api):
    resp = api.post("/api/v1/stations/ST-B/stream/start")
    assert resp.status_code == 400
    assert "RTSP" in resp.json()["detail"]


def test_stream_api_permissions_when_auth_on(api):
    original = settings.auth_enabled
    settings.auth_enabled = True
    try:
        assert api.post("/api/v1/stations/ST-A/stream/start").status_code == 401
    finally:
        settings.auth_enabled = original


# ---------------------------------------------------------------------------
# ffmpeg 直通链路
# ---------------------------------------------------------------------------

def test_capture_cmd_live_flags():
    from app.media.ffmpeg import CaptureSpec, build_capture_cmd

    cmd = build_capture_cmd(
        CaptureSpec(url="rtsp://demo/live", width=1280, height=720, target_fps=8, hwaccel="none")
    )
    joined = " ".join(cmd)
    assert "-rtsp_transport" in cmd
    assert "-fflags" in cmd and "nobuffer" in cmd[cmd.index("-fflags") + 1]
    assert "fps=8.000000" in joined
    # 强制输出尺寸，避免分辨率变化时 rawvideo 帧错位
    assert "scale=1280:720" in joined
    # 网络冻结时让 ffmpeg 自己退出，并关闭多余的解码帧线程
    assert "500000" in cmd
    assert "-timeout" in cmd and "5000000" in cmd
    assert "-rw_timeout" in cmd
    assert cmd[cmd.index("-threads") + 1] == "1"
    assert cmd[cmd.index("-sws_flags") + 1] == "fast_bilinear"


def test_capture_cmd_rejects_unknown_hwaccel():
    from app.media.ffmpeg import CaptureSpec, build_capture_cmd

    with pytest.raises(ValueError, match="硬件解码器"):
        build_capture_cmd(CaptureSpec(url="rtsp://demo/live", width=16, height=16, hwaccel="bogus"))


def test_ffmpeg_capture_reads_raw_frames(video):
    from app.media.ffmpeg import FFmpegCapture, find_ffmpeg

    try:
        find_ffmpeg()
    except Exception:
        pytest.skip("未安装 ffmpeg")
    cap = FFmpegCapture(video, target_fps=10, loop=False, hwaccel="none")
    try:
        frames = [cap.read() for _ in range(3)]
    finally:
        cap.release()
    assert all(frame is not None for frame in frames)
    assert frames[0].shape == (120, 160, 3)
    assert cap.backend == "ffmpeg"


def test_capture_falls_back_to_opencv(video, monkeypatch):
    from app.perception import rtsp

    monkeypatch.setattr(rtsp.settings, "rtsp_use_ffmpeg", False)
    cap = rtsp._open_capture(video, True, 10)
    try:
        assert cap.backend == "cv2"
        assert cap.read() is not None
    finally:
        cap.release()


def test_worker_raw_sample_and_decoupling(video):
    """处理慢时必须继续拉流并丢旧帧，而不是把 RTSP 缓冲拖满。"""
    samples = []

    def slow(sample):
        samples.append(sample)
        time.sleep(0.15)

    worker = StreamWorker(
        StreamConfig(station_id="ST-R", url=video, target_fps=10, loop=True),
        on_sample=slow,
    )
    worker.start()
    try:
        assert wait_until(lambda: worker.stats.frames >= 1 and worker.stats.dropped_frames >= 1)
    finally:
        worker.stop()

    assert samples, "应至少处理一帧"
    assert samples[0].image is not None
    assert samples[0].image_b64 is None, "原始帧路径不应强制 JPEG 编码"
    assert worker.stats.decode_backend == "ffmpeg"
    assert worker.stats.captured_frames >= worker.stats.frames
    assert worker.stats.dropped_frames >= 1
    assert worker.stats.queue_depth == 0


def test_manager_passes_raw_frame_to_pipeline(api, video, monkeypatch):
    ctx = api.app.state.ctx
    packets = []
    original = ctx.pipeline.ingest_frame

    def spy(frame):
        packets.append(frame)
        return original(frame)

    monkeypatch.setattr(ctx.pipeline, "ingest_frame", spy)
    ctx.streams.start("ST-A", url=video)
    try:
        assert wait_until(lambda: len(packets) >= 1)
    finally:
        ctx.streams.stop("ST-A")

    assert packets, "StreamManager 应把帧送入 pipeline"
    assert any(getattr(packet, "image", None) is not None for packet in packets)
    assert all(packet.source == "rtsp" for packet in packets)


# ---------------------------------------------------------------------------
# 生命周期与失败注入（对应评审的 Critical / Major 项）
# ---------------------------------------------------------------------------

class _FakeProc:
    """可控的 ffmpeg 子进程：硬件解码命令返回失败，软解返回整帧。"""

    def __init__(self, cmd):
        self.cmd = cmd
        self.timed_out = False
        _FakeProc.commands.append(cmd)

    commands: list[list[str]] = []

    def read_into(self, buffer, *, timeout=None):
        if "-hwaccel" in self.cmd:
            return 0
        buffer[:] = b"\x01" * len(buffer)
        return len(buffer)

    def poll(self):
        return 0

    def stderr_tail(self):
        return "CUDA error: no capable devices" if "-hwaccel" in self.cmd else ""

    def terminate(self):
        pass


def test_capture_falls_back_to_software(monkeypatch):
    from app.media import ffmpeg as media

    _FakeProc.commands = []
    monkeypatch.setattr(media, "find_ffmpeg", lambda *args, **kwargs: "/fake/ffmpeg")
    monkeypatch.setattr(media, "FFmpegProcess", _FakeProc)

    cap = media.FFmpegCapture(
        "rtsp://demo/live", width=160, height=120, target_fps=10, hwaccel="auto"
    )
    try:
        frame = cap.read()
    finally:
        cap.release()

    assert frame is not None and frame.shape == (120, 160, 3)
    assert cap.hwaccel == "none"
    assert "-hwaccel" in _FakeProc.commands[0]
    assert "-hwaccel" not in _FakeProc.commands[1]
    # 回退前的原始错误必须保留，不能只剩「读帧失败」
    assert "CUDA error" in (cap.last_error or "")


def test_capture_reports_short_frame_and_stops_reading(monkeypatch):
    from app.media import ffmpeg as media

    class ShortProc(_FakeProc):
        def read_into(self, buffer, *, timeout=None):
            return max(1, len(buffer) // 2)

        def poll(self):
            return None

    monkeypatch.setattr(media, "find_ffmpeg", lambda *args, **kwargs: "/fake/ffmpeg")
    monkeypatch.setattr(media, "FFmpegProcess", ShortProc)

    cap = media.FFmpegCapture("rtsp://demo/live", width=160, height=120, hwaccel="none")
    try:
        assert cap.read() is None
        assert "帧数据不完整" in (cap.last_error or "")
        assert cap.read() is None, "半帧之后继续读只会错位，应直接交给上层重连"
    finally:
        cap.release()


class _ExplodingCapture:
    backend = "boom"

    def read(self):
        raise RuntimeError("管道被并发关闭")

    def release(self):
        pass


def test_worker_survives_capture_exception(monkeypatch):
    monkeypatch.setattr(settings, "rtsp_reconnect_seconds", 0.05)
    worker = StreamWorker(
        StreamConfig(station_id="ST-E", url="rtsp://demo/live", target_fps=10),
        on_sample=lambda sample: None,
        capture_factory=lambda url, loop: _ExplodingCapture(),
    )
    worker.start()
    try:
        assert wait_until(lambda: worker.stats.reconnects >= 2)
        assert "管道被并发关闭" in (worker.stats.last_error or "")
        assert worker.stats.state == "reconnecting"
    finally:
        worker.stop()

    assert worker.stats.state == "stopped"


class _FastCapture:
    backend = "fake"

    def __init__(self):
        self.n = 0
        self.released = False

    def read(self):
        self.n += 1
        frame = np.zeros((24, 32, 3), np.uint8)
        frame[0, 0, 0] = self.n % 255
        return frame

    def release(self):
        self.released = True


def test_worker_stop_is_bounded_with_slow_processor(monkeypatch):
    worker = StreamWorker(
        StreamConfig(station_id="ST-S", url="rtsp://demo/live", target_fps=30),
        on_sample=lambda sample: time.sleep(0.3),
        capture_factory=lambda url, loop: _FastCapture(),
    )
    worker.start()
    assert wait_until(lambda: worker.stats.frames >= 1)
    started = time.monotonic()
    worker.stop()
    elapsed = time.monotonic() - started

    assert elapsed < 3.0, f"停止不应被慢处理拖死，实际 {elapsed:.2f}s"
    assert worker.stats.state == "stopped"
    assert worker.stats.queue_depth == 0
    assert worker._processor is not None and not worker._processor.is_alive()


def test_settings_validate_stream_env(monkeypatch):
    from app.core.config import _env_choice, _env_int_range
    from app.core.options import HWACCEL_CHOICES

    monkeypatch.setenv("RTSP_JPEG_QUALITY", "0")
    monkeypatch.setenv("RTSP_HWACCEL", "bogus")
    monkeypatch.setenv("RTSP_TRANSPORT", "carrier-pigeon")

    assert _env_int_range("RTSP_JPEG_QUALITY", 90, 1, 100) == 1
    with pytest.warns(RuntimeWarning):
        assert _env_choice("RTSP_HWACCEL", "auto", HWACCEL_CHOICES) == "auto"
    with pytest.warns(RuntimeWarning):
        assert _env_choice("RTSP_TRANSPORT", "tcp", frozenset({"tcp", "udp"})) == "tcp"


def test_settings_env_bool_case_insensitive(monkeypatch):
    from app.core.config import _env_bool

    # 假值：大小写与别名均应识别
    monkeypatch.setenv("X", "FALSE")
    assert _env_bool("X", True) is False
    monkeypatch.setenv("X", "OFF")
    assert _env_bool("X", True) is False
    # 真值：大小写与别名均应识别
    monkeypatch.setenv("X", "yes")
    assert _env_bool("X", True) is True
    monkeypatch.setenv("X", "ON")
    assert _env_bool("X", True) is True
    # 非法值：告警并回退默认值
    monkeypatch.setenv("X", "bogus")
    with pytest.warns(RuntimeWarning):
        assert _env_bool("X", True) is True


# ---------------------------------------------------------------------------
# 凭据脱敏、缓存、看门狗与观测
# ---------------------------------------------------------------------------

def test_mask_text_credentials():
    from app.core.utils import mask_text_credentials

    raw = "open rtsp://admin:secret@10.0.0.1:554/live failed; http://u:p@host/x"
    masked = mask_text_credentials(raw)
    assert "admin" not in masked and "secret" not in masked and "u:p" not in masked
    assert masked.count("***@") == 2
    assert mask_text_credentials("rtsp://host:554/live") == "rtsp://host:554/live"


class _CredentialCapture:
    backend = "bad"

    def read(self):
        raise RuntimeError("failed rtsp://admin:secret@10.0.0.1/live")

    def release(self):
        pass


def test_worker_masks_credentials_in_last_error(monkeypatch):
    monkeypatch.setattr(settings, "rtsp_reconnect_seconds", 0.05)
    worker = StreamWorker(
        StreamConfig(station_id="ST-C", url="rtsp://demo/live", target_fps=10),
        on_sample=lambda sample: None,
        capture_factory=lambda url, loop: _CredentialCapture(),
    )
    worker.start()
    try:
        assert wait_until(
            lambda: worker.stats.last_error and "***@" in worker.stats.last_error
        )
        dumped = worker.stats.to_dict()["last_error"]
        assert "admin" not in dumped and "secret" not in dumped
    finally:
        worker.stop()


def test_probe_capture_size_is_cached(monkeypatch):
    from app.media import ffmpeg

    class FakeCap:
        opens = 0

        def __init__(self, *args, **kwargs):
            FakeCap.opens += 1

        def isOpened(self):
            return True

        def get(self, prop):
            return 640 if prop == cv2.CAP_PROP_FRAME_WIDTH else 360

        def release(self):
            pass

    monkeypatch.setattr(cv2, "VideoCapture", FakeCap)
    assert ffmpeg.probe_capture_size("rtsp://demo/live") == (640, 360)
    assert ffmpeg.probe_capture_size("rtsp://demo/live") == (640, 360)
    assert FakeCap.opens == 1, "同一个 URL 应复用探测结果"

    ffmpeg.clear_caches()
    assert ffmpeg.probe_capture_size("rtsp://demo/live") == (640, 360)
    assert FakeCap.opens == 2


def test_hwaccel_failure_is_cached_between_captures(monkeypatch):
    from app.media import ffmpeg as media

    _FakeProc.commands = []
    monkeypatch.setattr(media, "find_ffmpeg", lambda *args, **kwargs: "/fake/ffmpeg")
    monkeypatch.setattr(media, "FFmpegProcess", _FakeProc)

    first = media.FFmpegCapture(
        "rtsp://demo/live", width=160, height=120, target_fps=10, hwaccel="auto"
    )
    try:
        assert first.read() is not None
        assert first.hwaccel == "none"
        assert "回退" in (first.fallback_reason or "")
    finally:
        first.release()

    second = media.FFmpegCapture(
        "rtsp://demo/live", width=160, height=120, target_fps=10, hwaccel="auto"
    )
    try:
        assert second.hwaccel == "none"
        assert "最近硬解失败" in (second.fallback_reason or "")
        assert "-hwaccel" not in _FakeProc.commands[-1], "第二次不应再试硬件解码"
    finally:
        second.release()


def test_watchdog_kills_blocked_read():
    from app.media.ffmpeg import FFmpegProcess

    proc = FFmpegProcess([sys.executable, "-c", "import time; time.sleep(10)"])
    started = time.monotonic()
    try:
        read = proc.read_into(memoryview(bytearray(32)), timeout=0.2)
    finally:
        proc.terminate()

    assert read == 0
    assert proc.timed_out is True
    assert time.monotonic() - started < 3.0


def test_stats_queue_wait_and_stall():
    now = datetime.now()
    stats = StreamStats(
        state="running",
        started_at=now - timedelta(seconds=40),
        last_frame_at=now - timedelta(seconds=30),
        read_timeout_seconds=5,
    )
    row = stats.to_dict()
    assert row["stalled"] is True
    assert row["last_frame_age_seconds"] >= 29

    stats.record_queue_wait(12.34)
    stats.record_queue_wait(7.66)
    assert stats.to_dict()["queue_wait_ms"] == 10.0
    assert stats.to_dict()["queue_wait_max_ms"] == 12.3


def test_worker_records_queue_wait(video):
    worker = StreamWorker(
        StreamConfig(station_id="ST-Q", url=video, target_fps=10, loop=True),
        on_sample=lambda sample: time.sleep(0.2),
    )
    worker.start()
    try:
        assert wait_until(lambda: worker.stats.frames >= 2)
    finally:
        worker.stop()

    assert worker.stats.queue_wait_ms > 0
    assert worker.stats.queue_wait_max_ms > 0


def test_stream_max_streams_guard(api, video, monkeypatch):
    ctx = api.app.state.ctx
    monkeypatch.setattr(settings, "rtsp_max_streams", 1)
    ctx.streams.start("ST-A", url=video)
    try:
        with pytest.raises(ValueError, match="最大并发拉流路数"):
            ctx.streams.start("ST-B", url=video)
        status = ctx.streams.status()
        assert status["max_streams"] == 1
        assert status["active_streams"] == 1
    finally:
        ctx.streams.stop("ST-A")

    metrics = api.get("/api/v1/metrics").json()
    assert "sensing" in metrics


def test_capture_caps_oversized_source(monkeypatch):
    from app.media import ffmpeg as media

    monkeypatch.setattr(media, "find_ffmpeg", lambda *args, **kwargs: "/fake/ffmpeg")
    monkeypatch.setattr(media, "FFmpegProcess", _FakeProc)
    monkeypatch.setattr(
        media, "probe_capture_size", lambda *args, **kwargs: (3840, 2160)
    )

    cap = media.FFmpegCapture("rtsp://demo/live", max_dim=1280, hwaccel="none")
    try:
        assert (cap.width, cap.height) == (1280, 720)
    finally:
        cap.release()


# --------------------------------------------------------------------------- #
# 重连退避抖动: 多路流不能在同一时刻集体重连
# --------------------------------------------------------------------------- #
def test_next_backoff_without_jitter_is_deterministic():
    import random

    from app.perception.rtsp import next_backoff

    assert next_backoff(1.0, base=1.0, jitter=0.0) == 2.0
    assert next_backoff(20.0, base=1.0, jitter=0.0) == 30.0  # 上限封顶
    assert next_backoff(1.0, base=1.0, jitter=0.0, rng=random.Random(1)) == 2.0


def test_next_backoff_with_jitter_stays_in_band_and_spreads():
    import random

    from app.perception.rtsp import next_backoff

    rng = random.Random(20261126)
    values = [next_backoff(2.0, base=1.0, jitter=0.25, rng=rng) for _ in range(200)]
    assert all(3.0 <= value <= 5.0 for value in values)  # 2.0*2=4.0, ±25%
    assert len(set(values)) > 50, "抖动应产生足够分散的等待时间"
    assert next_backoff(0.0, base=0.05, jitter=1.0) >= 0.05


def test_worker_backoff_reads_jitter_setting(monkeypatch):
    worker = StreamWorker(
        StreamConfig(station_id="ST-A", url="rtsp://demo/live"),
        on_sample=lambda sample: None,
    )
    try:
        monkeypatch.setattr(settings, "rtsp_reconnect_seconds", 1.0)
        monkeypatch.setattr(settings, "rtsp_reconnect_jitter", 0.0)
        assert worker._next_backoff(1.0) == 2.0
        monkeypatch.setattr(settings, "rtsp_reconnect_jitter", 0.5)
        samples = {worker._next_backoff(1.0) for _ in range(50)}
        assert all(1.0 <= value <= 3.0 for value in samples)
        assert len(samples) > 10
    finally:
        worker.stop()


# --------------------------------------------------------------------------- #
# 停流后保留最后一次统计, 且不残留 worker
# --------------------------------------------------------------------------- #
def test_stop_retires_worker_but_keeps_last_stats(api, video):
    ctx = api.app.state.ctx
    ctx.streams.start("ST-A", url=video)
    try:
        assert wait_until(lambda: ctx.streams.workers["ST-A"].stats.frames >= 1)
    finally:
        stats = ctx.streams.stop("ST-A")

    assert "ST-A" not in ctx.streams.workers, "停流后应移出 worker 字典"
    assert stats["state"] == "stopped"
    rows = {row["station_id"]: row for row in ctx.streams.status()["stations"]}
    assert rows["ST-A"]["frames"] >= 1, "停流后仍应能看到最后一段运行数据"
    again = ctx.streams.stop("ST-A")
    assert again["state"] == "stopped" and again["frames"] == rows["ST-A"]["frames"]


# --------------------------------------------------------------------------- #
# ffprobe 尺寸探测: 可用则省掉一路 OpenCV 会话, 不可用则静默降级
# --------------------------------------------------------------------------- #
def test_parse_size_output_accepts_common_formats():
    from app.media.ffmpeg import _parse_size_output

    assert _parse_size_output("1280x720\n") == (1280, 720)
    assert _parse_size_output("1920,1080\n") == (1920, 1080)
    assert _parse_size_output("\n 640x480 \n") == (640, 480)
    assert _parse_size_output("") is None
    assert _parse_size_output("N/A\n") is None


def test_probe_size_ffprobe_parses_success(monkeypatch):
    from types import SimpleNamespace

    from app.media import ffmpeg as media

    monkeypatch.setattr(media, "find_ffprobe", lambda *args, **kwargs: "/fake/ffprobe")
    captured = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["timeout"] = kwargs.get("timeout")
        return SimpleNamespace(returncode=0, stdout=b"1920x1080\n", stderr=b"")

    monkeypatch.setattr(media.subprocess, "run", fake_run)
    assert media.probe_size_ffprobe("rtsp://demo/live", timeout_ms=1500) == (1920, 1080)
    assert "-rtsp_transport" in captured["cmd"]
    assert "-rw_timeout" in captured["cmd"]
    assert captured["timeout"] == 1.5


def test_probe_size_ffprobe_degrades_without_binary(monkeypatch):
    from app.media import ffmpeg as media

    monkeypatch.setattr(media, "find_ffprobe", lambda *args, **kwargs: None)

    def boom(*args, **kwargs):
        raise AssertionError("没有 ffprobe 时不应启动子进程")

    monkeypatch.setattr(media.subprocess, "run", boom)
    assert media.probe_size_ffprobe("rtsp://demo/live") is None


def test_probe_size_ffprobe_swallows_failures(monkeypatch):
    import subprocess
    from types import SimpleNamespace

    from app.media import ffmpeg as media

    monkeypatch.setattr(media, "find_ffprobe", lambda *args, **kwargs: "/fake/ffprobe")
    monkeypatch.setattr(
        media.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(returncode=1, stdout=b"", stderr=b"timeout"),
    )
    assert media.probe_size_ffprobe("rtsp://demo/live") is None

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd="ffprobe", timeout=1)

    monkeypatch.setattr(media.subprocess, "run", timeout)
    assert media.probe_size_ffprobe("rtsp://demo/live") is None


def test_probe_capture_size_falls_back_to_opencv(monkeypatch, video):
    from app.media import ffmpeg as media

    monkeypatch.setattr(media, "probe_size_ffprobe", lambda *args, **kwargs: None)
    media.clear_caches()
    assert media.probe_capture_size(video, ttl=0) == (160, 120)


def test_probe_capture_size_uses_ffprobe_and_caches(monkeypatch, video):
    from app.media import ffmpeg as media

    monkeypatch.setattr(media, "probe_size_ffprobe", lambda *args, **kwargs: (1024, 576))
    media.clear_caches()
    assert media.probe_capture_size(video, ttl=60) == (1024, 576)

    def boom(*args, **kwargs):
        raise AssertionError("命中缓存时不应再探测")

    monkeypatch.setattr(media, "probe_size_ffprobe", boom)
    assert media.probe_capture_size(video, ttl=60) == (1024, 576)


# --------------------------------------------------------------------------- #
# 解码线程: 源越大越需要并行, 且多线程必须用 slice 避免帧延迟
# --------------------------------------------------------------------------- #
def test_capture_cmd_uses_single_slice_thread_for_1080p():
    from app.media.ffmpeg import CaptureSpec, build_capture_cmd

    cmd = build_capture_cmd(
        CaptureSpec(
            url="rtsp://demo/live",
            width=1920,
            height=1080,
            source_max_dim=1920,
            hwaccel="none",
        )
    )
    assert cmd[cmd.index("-threads") + 1] == "1"
    assert "-thread_type" not in cmd


def test_capture_cmd_scales_decode_threads_for_4k_source():
    from app.media.ffmpeg import CaptureSpec, build_capture_cmd

    cmd = build_capture_cmd(
        CaptureSpec(
            url="rtsp://demo/live",
            width=1280,
            height=720,          # 输出被压到 720p
            source_max_dim=3840,  # 但源是 4K, 解码压力按源算
            hwaccel="none",
        )
    )
    assert cmd[cmd.index("-threads") + 1] == "2"
    assert cmd[cmd.index("-thread_type") + 1] == "slice"


def test_capture_cmd_decode_threads_override_wins():
    from app.media.ffmpeg import CaptureSpec, build_capture_cmd

    cmd = build_capture_cmd(
        CaptureSpec(url="rtsp://demo/live", width=1280, height=720, source_max_dim=3840,
                    decode_threads=4, hwaccel="none")
    )
    assert cmd[cmd.index("-threads") + 1] == "4"


def test_capture_cmd_discards_corrupt_packets():
    from app.media.ffmpeg import CaptureSpec, build_capture_cmd

    cmd = build_capture_cmd(CaptureSpec(url="rtsp://demo/live", width=640, height=360))
    flags = cmd[cmd.index("-fflags") + 1]
    assert "discardcorrupt" in flags and "nobuffer" in flags
