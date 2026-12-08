"""图像字节级工具: 不做像素解码的头部解析与尺寸/像素数防护.

为什么在这里: api 上传、HTTP 检测器归一化、处置核销等多处都需要
"只知道尺寸" 的能力; cv2.imdecode 全图只为取宽高会浪费 9~80ms/帧
并给解压炸弹留内存窗口.
"""

from __future__ import annotations


def probe_image_size(data: bytes) -> tuple[int, int] | None:
    """从 JPEG/PNG 头部标记解析 (width, height), 不做像素解码.

    JPEG 尺寸在 SOF 段, PNG 在 IHDR 段, 都位于文件头部; 解析成本与分辨率无关.
    """
    if len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n":
        return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    if len(data) >= 4 and data[:2] == b"\xff\xd8":
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            # SOF0-SOF15, 排除 DHT(0xC4)/JPG(0xC8)/DAC(0xCC) 等非帧头标记
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                height = int.from_bytes(data[i + 5 : i + 7], "big")
                width = int.from_bytes(data[i + 7 : i + 9], "big")
                if width > 0 and height > 0:
                    return width, height
                return None
            # 无长度段标记: SOI/EOI/RST/TEM
            if marker in (0x01, 0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
                i += 2
                continue
            seg_len = int.from_bytes(data[i + 2 : i + 4], "big")
            if seg_len < 2:
                return None
            i += 2 + seg_len
    return None


def probe_b64_image_size(payload: str, max_probe_bytes: int = 8192) -> tuple[int, int] | None:
    """从 base64 图像 (可含 data-url 前缀) 解析尺寸, 先只解码头部前缀.

    前缀不解不出 (如大 EXIF 段把 JPEG SOF 推后) 时回退全量解码头部信息.
    """
    import base64

    raw_b64 = payload.split(",", 1)[-1]
    head_len = (len(raw_b64) // 4) * 4
    if head_len < 4:
        return None
    for cutoff in dict.fromkeys((min(head_len, max_probe_bytes), head_len)):
        try:
            size = probe_image_size(base64.b64decode(raw_b64[:cutoff]))
        except Exception:  # noqa: BLE001 - 截断的 base64/坏数据统一按解析失败处理
            size = None
        if size is not None:
            return size
    return None
