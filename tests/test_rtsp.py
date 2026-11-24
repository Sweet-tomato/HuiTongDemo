"""感知层: RTSP/本地视频拉流, 抽帧, 断流重连."""

from __future__ import annotations

import base64
import io
import os
import time

import cv2
import numpy as np
import pytest
from PIL import Image

from app.core.config import settings
from app.perception.rtsp import StreamConfig, StreamManager, StreamWorker, _Capture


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
    time.sleep(0.8)
    worker.stop()

    assert worker.stats.frames >= 3, f"应至少抽到 3 帧，实际 {worker.stats.frames}"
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
    time.sleep(0.9)
    worker.stop()

    assert worker.stats.reconnects >= 2
    assert attempts["n"] >= 3
    assert worker.stats.frames >= 1


def test_stream_manager_start_stop_status(api, video):
    ctx = api.app.state.ctx
    manager: StreamManager = ctx.streams

    started = manager.start("ST-A", url=video)
    assert started["state"] in ("connecting", "running")
    time.sleep(1.2)
    status = api.get("/api/v1/streams").json()
    row = next(s for s in status["stations"] if s["station_id"] == "ST-A")
    assert row["rtsp_url"] == video
    assert row["frames"] >= 1

    stopped = manager.stop("ST-A")
    assert stopped["state"] == "stopped"
    assert manager.status()["source"] in ("sim", "rtsp")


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
