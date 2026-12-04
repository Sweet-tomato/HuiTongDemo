"""大模型链路的降级与熔断用例.

覆盖三件事:
1. `VerifyOutcome.degraded` 与 `passed` 语义分离, 且能跨 gRPC JSON 信封往返;
2. VLM 不可用时按复检结论核销, 不误判 rejected、不重复派单;
3. `LlmBreaker` 连续失败后熔断, 冷却期满放行一次试探.
"""

from __future__ import annotations

import time

import pytest
from conftest import PHOTO, feed

from app.core.contracts import FramePacket, VerifyOutcome, VerifyRequest
from app.core.utils import now


def _verify_request() -> VerifyRequest:
    return VerifyRequest(
        case_id="C-TEST",
        station_id="ST-A",
        event_type="overflow",
        after_frame=FramePacket(station_id="ST-A", ts=now()),
        photo_b64="data:image/png;base64,AAA",
        note="已清运",
        station_name="南门垃圾分类亭",
    )


class _PassRedetect:
    name = "re-detect-v1"

    def __init__(self) -> None:
        self.calls = 0

    def verify(self, request: VerifyRequest) -> VerifyOutcome:
        self.calls += 1
        return VerifyOutcome(True, 0.9, "复检未检出目标事件")


class _FakeVlm:
    name = "agent-vlm"
    available = True

    def __init__(self, outcome: VerifyOutcome) -> None:
        self.outcome = outcome

    def verify(self, request: VerifyRequest) -> VerifyOutcome:
        return self.outcome

    def describe(self) -> dict[str, object]:
        return {"engine": self.name, "available": True}


def _chained(vlm_outcome: VerifyOutcome):
    from app.reasoning.agent import ChainedVerifier

    chained = ChainedVerifier(object(), _FakeVlm(vlm_outcome))
    redetect = _PassRedetect()
    chained.redetect = redetect
    return chained, redetect


def test_degraded_vlm_falls_back_to_redetect_verdict():
    """VLM 降级 = 没法判, 必须按复检结论核销, 不能打回整改."""
    chained, _ = _chained(
        VerifyOutcome(False, 0.0, "VLM 核验异常（APITimeoutError）", checker="agent-vlm", degraded=True)
    )
    outcome = chained.verify(_verify_request())
    assert outcome.passed is True
    assert outcome.degraded is True
    assert "复检通过" in outcome.reason and "不可用" in outcome.reason


def test_genuine_vlm_failure_still_rejects():
    """真实判为不合格时仍要 reject 并带上 remaining, 现有回退整改逻辑不变."""
    chained, _ = _chained(VerifyOutcome(False, 0.0, "照片里垃圾还在", checker="agent-vlm"))
    outcome = chained.verify(_verify_request())
    assert outcome.passed is False
    assert outcome.degraded is False
    assert outcome.remaining and outcome.remaining[0].class_key == "overflow"


def test_degraded_flag_survives_grpc_codec():
    """VerifyOutcome 走 JSON 信封时 degraded 不能丢; 旧端不回传时按 False 兜底."""
    from app.rpc import codec

    payload = codec.wrap(
        VerifyOutcome(False, 0.0, "VLM 核验异常", checker="agent-vlm", degraded=True)
    )
    restored = codec.restore(VerifyOutcome, codec.unwrap(payload))
    assert restored.degraded is True and restored.checker == "agent-vlm"

    legacy = codec.restore(VerifyOutcome, {"passed": False, "score": 0.0, "reason": "旧端"})
    assert legacy.degraded is False


def test_agent_vlm_verifier_marks_all_degrade_paths():
    """三类"没法判"都要打上 degraded, 否则上层会把它们当成真判定失败."""
    from app.reasoning.agent import AgentVlmVerifier

    class _Provider:
        name = "openai"

        def __init__(self, result: dict) -> None:
            self.result = result

        def verify_disposal(self, payload: dict) -> dict:
            return self.result

    verifier = AgentVlmVerifier()
    verifier.provider_name = "openai"
    verifier.provider = _Provider({"passed": False, "degraded": True, "reason": "模型不可用"})
    assert verifier.verify(_verify_request()).degraded is True

    def _boom(payload: dict) -> dict:
        raise TimeoutError("upstream timeout")

    verifier.provider = _Provider({})
    verifier.provider.verify_disposal = _boom
    assert verifier.verify(_verify_request()).degraded is True

    verifier.provider = _Provider({"passed": False, "reason": "照片里垃圾还在"})
    real = verifier.verify(_verify_request())
    assert real.passed is False and real.degraded is False


def test_http_handle_accepts_degraded_vlm_without_repush(api, monkeypatch):
    """端到端: VLM 降级时工单核销通过, 且不触发"回退整改"的重新派单."""
    ctx = api.app.state.ctx
    store = ctx.store
    case_id = feed(api, "ST-A", ["overflow"])[-1]["cases"][0]["case_id"]
    pushes_before = len(store.list_pushes(case_id=case_id))

    chained, _ = _chained(
        VerifyOutcome(False, 0.0, "VLM 核验异常（APITimeoutError）", checker="agent-vlm", degraded=True)
    )
    monkeypatch.setattr(ctx.pipeline, "verifier", chained)

    body = api.post(f"/api/v1/cases/{case_id}/handle", json={"photo_base64": PHOTO}).json()
    assert body["passed"] is True
    assert body["degraded"] is True
    assert body["case"]["status"] == "verified"
    assert len(store.list_pushes(case_id=case_id)) == pushes_before


def test_breaker_opens_and_then_probes_after_cooldown():
    from app.reasoning.agent_provider import LlmBreaker

    breaker = LlmBreaker(threshold=3, cooldown=0.2)
    assert breaker.allow() and not breaker.open and not breaker.fused

    for _ in range(3):
        assert breaker.allow()
        breaker.fail(RuntimeError("connection reset"))

    assert breaker.open and breaker.trips == 1
    assert not breaker.allow() and breaker.fused
    assert "connection reset" in (breaker.last_error or "")

    time.sleep(0.25)
    # 冷却期满放行一次试探, 成功后清零
    assert breaker.allow()
    breaker.ok()
    assert not breaker.open and breaker.failures == 0
    assert breaker.describe()["trips"] == 1


def test_breaker_resets_on_success():
    from app.reasoning.agent_provider import LlmBreaker

    breaker = LlmBreaker(threshold=2, cooldown=60.0)
    breaker.fail(RuntimeError("boom"))
    breaker.ok()
    breaker.fail(RuntimeError("boom"))
    assert not breaker.open, "成功一次应清零连续失败计数"
    breaker.fail(RuntimeError("boom"))
    assert breaker.open
