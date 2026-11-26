"""跨层共享的媒体选项.

放在 core 层是为了让配置层和媒体层都能引用同一份枚举, 避免 core -> media 的反向依赖.
"""

from __future__ import annotations

# ffmpeg 的 -hwaccel 只接受固定枚举; 任意字符串会让每次连接都失败
HWACCEL_CHOICES = frozenset(
    {
        "auto",
        "none",
        "cpu",
        "off",
        "cuda",
        "cuvid",
        "qsv",
        "vaapi",
        "d3d11va",
        "dxva2",
        "videotoolbox",
        "vulkan",
        "opencl",
        "drm",
    }
)
NO_HWACCEL = frozenset({"none", "cpu", "off"})
TRANSPORT_CHOICES = frozenset({"tcp", "udp", "udp_multicast", "http", "https"})


def validate_hwaccel(value: str) -> str:
    """校验硬件解码器名称, 返回规范化的小写值."""
    normalized = (value or "").strip().lower()
    if normalized and normalized not in HWACCEL_CHOICES:
        choices = ", ".join(sorted(HWACCEL_CHOICES))
        raise ValueError(f"不支持的硬件解码器 {value!r}，可选：{choices}")
    return normalized
