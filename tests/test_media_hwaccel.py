"""硬解失败判定回归测试: 只有设备级失败才拉黑硬解, 编解码问题不误判."""

from app.media.ffmpeg import _looks_like_hwaccel_failure


def test_no_capable_devices() -> None:
    assert _looks_like_hwaccel_failure(
        "failed to initialise hardware accelerator: no capable devices"
    ) is True


def test_hwaccel_not_supported() -> None:
    assert _looks_like_hwaccel_failure("hwaccel not supported for this codec") is True


def test_unsupported_profile() -> None:
    assert _looks_like_hwaccel_failure("unsupported profile (high 10)") is False


def test_unsupported_codec() -> None:
    assert _looks_like_hwaccel_failure("unsupported codec h265") is False


def test_decode_slice_header() -> None:
    assert _looks_like_hwaccel_failure("decode_slice_header error") is False


def test_vaapi_cannot_load_driver() -> None:
    assert _looks_like_hwaccel_failure("vaapi: cannot load driver") is True
