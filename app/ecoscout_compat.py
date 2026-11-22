"""Ecoscout 智能体代码的兼容层.

Ecoscout 的 `app/agent/llm_provider.py` 顶部依赖 `app.config` / `app.constants`,
而本项目自己的包也叫 `app`, 直接 import 会撞名. 所以这里提供同名符号的最小实现,
再配合 `ecoscout_agent.py` 的源码级导入重写, 做到"复用其代码, 不改其仓库, 不撞包名".
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from enum import Enum
from typing import Any

from .config import settings


# ---- 与 Ecoscout app/constants.py 保持一致的枚举与兜底映射 ----
class Severity(str, Enum):
    info = "info"
    warning = "warning"
    critical = "critical"


class AssignedRole(str, Enum):
    cleaner = "cleaner"
    property = "property"
    grid = "grid"


ALERT_SEVERITY_MAP: dict[str, Severity] = {
    "fire": Severity.critical,
    "smoke": Severity.critical,
    "overflow": Severity.warning,
    "garbage": Severity.warning,
    "litter": Severity.warning,
}

SEVERITY_ROLE_MAP: dict[Severity, AssignedRole] = {
    Severity.info: AssignedRole.cleaner,
    Severity.warning: AssignedRole.cleaner,
    Severity.critical: AssignedRole.grid,
}


@dataclass(slots=True)
class AgentSettings:
    """Ecoscout 智能体需要的配置子集, 由本项目的 Settings 映射而来."""

    agent_provider: str
    llm_api_key: str
    llm_base_url: str
    llm_model: str
    llm_vlm_model: str
    llm_temperature: float
    llm_timeout_seconds: float
    llm_max_tokens: int


def get_settings() -> AgentSettings:
    return AgentSettings(
        agent_provider=os.environ.get("AGENT_PROVIDER", settings.agent_provider).lower(),
        llm_api_key=settings.llm_api_key,
        llm_base_url=settings.llm_base_url or "https://api.openai.com/v1",
        llm_model=settings.llm_model or "gpt-4o-mini",
        llm_vlm_model=settings.llm_vlm_model or settings.llm_model or "gpt-4o-mini",
        llm_temperature=settings.llm_temperature,
        llm_timeout_seconds=settings.llm_timeout,
        llm_max_tokens=settings.llm_max_tokens,
    )


# 类型占位: Ecoscout 代码只在类型注解里用到 Settings(`from __future__ import annotations` 下不求值)
Settings = Any
