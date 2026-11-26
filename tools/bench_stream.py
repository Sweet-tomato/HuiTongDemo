"""拉流链路基准：验证目标设备上的采集帧率、推理帧率、丢帧与解码后端。

用法：
    python -m tools.bench_stream path/to/video.mp4 --fps 10 --infer-ms 250 --duration 5
    python -m tools.bench_stream rtsp://192.168.1.20:554/stream1 --fps 8 --infer-ms 80

说明：
  * `--infer-ms` 用 sleep 模拟单帧推理耗时，便于在没有模型时评估调度；
  * 真实模型请直接运行主服务，观察 /api/v1/streams 的 infer_fps 与 dropped_frames。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import settings  # noqa: E402
from app.core.runtime import apply_runtime_settings  # noqa: E402
from app.media.ffmpeg import find_ffmpeg  # noqa: E402
from app.perception.rtsp import StreamConfig, StreamWorker  # noqa: E402


def cpu_seconds(who: str) -> float | None:
    """取进程/子进程累计 CPU 秒数; 平台不支持时返回 None (Windows 无 RUSAGE_CHILDREN).

    ffmpeg 是子进程, 只有被回收后才会计入 RUSAGE_CHILDREN, 因此要在 stop() 之后读.
    """
    try:
        import resource

        usage = resource.getrusage(getattr(resource, who))
        return usage.ru_utime + usage.ru_stime
    except Exception:
        return None


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("source", help="视频文件路径或 rtsp:// 地址")
    parser.add_argument("--fps", type=float, default=10.0, help="解码侧抽帧目标")
    parser.add_argument("--infer-ms", type=float, default=0.0, help="模拟单帧推理耗时（毫秒）")
    parser.add_argument("--duration", type=float, default=5.0, help="采样时长（秒）")
    parser.add_argument("--cv2", action="store_true", help="强制使用 OpenCV 拉流（对照组）")
    parser.add_argument("--hwaccel", default=settings.rtsp_hwaccel, help="auto/cuda/qsv/vaapi/none")
    parser.add_argument(
        "--max-dim",
        type=int,
        default=settings.rtsp_max_dim,
        help="自动探测时输出最长边上限（默认沿用 RTSP_MAX_DIM，0=不缩放）",
    )
    parser.add_argument(
        "--decode-threads",
        type=int,
        default=settings.rtsp_decode_threads,
        help="解码线程数；0=按源分辨率自动（<=1080p 用 1，更大用 2）",
    )
    args = parser.parse_args()

    apply_runtime_settings()
    settings.rtsp_use_ffmpeg = not args.cv2
    settings.rtsp_hwaccel = args.hwaccel
    settings.rtsp_target_fps = args.fps
    settings.rtsp_max_dim = args.max_dim
    settings.rtsp_decode_threads = args.decode_threads

    try:
        print(f"ffmpeg: {find_ffmpeg(settings.ffmpeg_binary or None)}")
    except Exception as exc:
        print(f"ffmpeg: 不可用（{exc}），将回退 OpenCV")

    def on_sample(_sample) -> None:
        if args.infer_ms > 0:
            time.sleep(args.infer_ms / 1000.0)

    worker = StreamWorker(
        StreamConfig(station_id="BENCH", url=args.source, target_fps=args.fps, loop=True),
        on_sample=on_sample,
    )
    child_before = cpu_seconds("RUSAGE_CHILDREN")
    self_before = cpu_seconds("RUSAGE_SELF")
    worker.start()
    try:
        time.sleep(args.duration)
    except KeyboardInterrupt:
        pass
    finally:
        worker.stop()

    stats = worker.stats.to_dict()
    captured = max(1, int(stats.get("captured_frames") or 0))
    child_after = cpu_seconds("RUSAGE_CHILDREN")
    self_after = cpu_seconds("RUSAGE_SELF")
    supported = None not in (child_before, child_after, self_before, self_after)
    cpu: dict[str, object] = {
        "supported": supported,
        "wall_s": args.duration,
        "decode_threads": args.decode_threads or "auto",
    }
    if supported:
        decode_s = max(0.0, (child_after or 0.0) - (child_before or 0.0))
        worker_s = max(0.0, (self_after or 0.0) - (self_before or 0.0))
        cpu.update(
            {
                "decode_s": round(decode_s, 3),
                "worker_s": round(worker_s, 3),
                "decode_ms_per_frame": round(decode_s * 1000 / captured, 2),
                "worker_ms_per_frame": round(worker_s * 1000 / captured, 2),
                "decode_core_usage": round(decode_s / max(args.duration, 0.001), 2),
            }
        )
    else:
        cpu["note"] = "当前平台不支持 RUSAGE_CHILDREN（Windows），CPU 统计需在 Linux 端侧运行"
    stats["cpu"] = cpu
    print(json.dumps(stats, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
