"""IPC 开销基准：Rust sidecar 的 HTTP(TCP)/HTTP(UDS) 往返延迟。

前置：同容器内先启动 ./sidecar（rust:slim 编译产物），再跑本脚本。
    docker run --rm -v /mnt/d/Rust/HuiTongDemo:/src --workdir /src \
        huitong-demo:test sh -c "/src/tools/bench/sidecar & sleep 0.5; python tools/bench_ipc.py"

对照组：进程内函数调用（检测器 detect 的调用开销）与本应用真实端点延迟。
"""

from __future__ import annotations

import base64
import json
import statistics
import time

import httpx

TCP_URL = "http://127.0.0.1:18090/detect"
UDS_SOCK = "/tmp/sidecar.sock"
UDS_URL = "http://sidecar/detect"


def bench(name: str, fn, iters: int = 300) -> float:
    fn()
    fn()
    times = []
    for _ in range(iters):
        t0 = time.perf_counter()
        fn()
        times.append((time.perf_counter() - t0) * 1e6)
    times.sort()
    p50 = statistics.median(times)
    p95 = times[min(int(len(times) * 0.95), len(times) - 1)]
    print(f"{name:52s} p50={p50:9.1f}us  p95={p95:9.1f}us")
    return p50


def main() -> None:
    small = {"station_id": "ST-A", "detections": [{"class_key": "overflow"}]}  # ~100B
    jpg_like = base64.b64encode(b"x" * 300 * 1024).decode()  # ~400KB base64（一帧画面的量级）
    big = {"station_id": "ST-A", "image_b64": "data:image/jpeg;base64," + jpg_like}

    tcp = httpx.Client()
    uds = httpx.Client(transport=httpx.HTTPTransport(uds=UDS_SOCK))

    print("== sidecar IPC 往返（Rust std::net HTTP 服务器，keep-alive 复用连接）==")
    bench("HTTP/TCP  小请求 ~100B", lambda: tcp.post(TCP_URL, json=small))
    bench("HTTP/UDS  小请求 ~100B", lambda: uds.post(UDS_URL, json=small))
    bench("HTTP/TCP  大请求 ~400KB(base64 帧)", lambda: tcp.post(TCP_URL, json=big), 100)
    bench("HTTP/UDS  大请求 ~400KB(base64 帧)", lambda: uds.post(UDS_URL, json=big), 100)

    print("\n== 每次新建 TCP 连接（无 keep-alive 的最坏形态）==")
    def fresh():
        httpx.post(TCP_URL, json=small, timeout=5)
    bench("HTTP/TCP 新建连接 小请求", fresh, 100)

    print("\n== 对照：进程内调用开销 ==")
    fns = [
        ("Python 空函数调用", lambda: None),
        ("Python json.dumps 小响应", lambda: json.dumps(small)),
        ("Python dict→JSON→dict 小 payload", lambda: json.loads(json.dumps(small))),
    ]
    for name, fn in fns:
        bench(name, fn, 2000)


if __name__ == "__main__":
    main()
