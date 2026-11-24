"""事件分类学: 事件类型, 等级, 角色, 路由, 话术.

这些常量直接对应申报表里的文字 (满溢 / 落地垃圾 / 混投 / 烟火隐患 / 人员违规投放,
保洁员 / 物业 / 社区网格员, 高危事件 5 秒推送等), 改动前请同步 README.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class EventSpec:
    key: str
    name: str
    level: str
    roles: tuple[str, ...]
    push_sla_seconds: float
    description: str
    suggestion: str
    need_photo_verify: bool = True


EVENT_SPECS: dict[str, EventSpec] = {
    "fire": EventSpec(
        key="fire",
        name="火情",
        level="P0",
        roles=("property", "grid"),
        push_sla_seconds=5.0,
        description="站点出现明火/燃烧物，存在火灾风险",
        suggestion="物业立即携带灭火器到场处置，同步通知网格员封锁站点并留存现场照片",
    ),
    "smoke": EventSpec(
        key="smoke",
        name="烟雾",
        level="P0",
        roles=("property", "grid"),
        push_sla_seconds=5.0,
        description="站点出现烟雾扩散，疑似烟头引燃或垃圾自燃",
        suggestion="物业 3 分钟内到场确认火源，必要时提级为火情并报消防",
    ),
    "overflow": EventSpec(
        key="overflow",
        name="垃圾桶满溢",
        level="P1",
        roles=("cleaner",),
        push_sla_seconds=3.0,
        description="桶体内容物超出桶口，垃圾外露",
        suggestion="保洁员 15 分钟内到场清运，清运后拍照回传核销",
    ),
    "litter": EventSpec(
        key="litter",
        name="落地垃圾",
        level="P2",
        roles=("cleaner",),
        push_sla_seconds=3.0,
        description="桶外地面存在散落/堆放垃圾",
        suggestion="保洁员到场清扫并检查桶位是否满溢",
    ),
    "mixed_waste": EventSpec(
        key="mixed_waste",
        name="混投错投",
        level="P2",
        roles=("grid",),
        push_sla_seconds=3.0,
        description="可回收物/厨余垃圾投入错误的桶",
        suggestion="网格员结合投放时段开展桶边引导，必要时调取投证人脸留证",
    ),
    "dumping": EventSpec(
        key="dumping",
        name="人员违规投放",
        level="P2",
        roles=("grid",),
        push_sla_seconds=3.0,
        description="检测到人员在非投放时段/区域随意丢弃垃圾",
        suggestion="网格员现场劝导并记录，屡次违规纳入社区公示",
    ),
}

EVENT_ORDER: tuple[str, ...] = ("fire", "smoke", "overflow", "litter", "mixed_waste", "dumping")

LEVELS: dict[str, dict[str, object]] = {
    "P0": {"name": "紧急", "color": "#e5484d", "escalate_after": 60.0, "roles": ("property", "grid")},
    "P1": {"name": "高", "color": "#f76b15", "escalate_after": 180.0, "roles": ("cleaner",)},
    "P2": {"name": "中", "color": "#f5a524", "escalate_after": 300.0, "roles": ("cleaner", "grid")},
}

LEVEL_RANK: dict[str, int] = {"P0": 0, "P1": 1, "P2": 2}

ROLES: dict[str, dict[str, str]] = {
    "cleaner": {"name": "保洁员", "color": "#12a594"},
    "property": {"name": "物业", "color": "#3e63dd"},
    "grid": {"name": "社区网格员", "color": "#8e4ec6"},
    "admin": {"name": "管理员", "color": "#6b7280"},
}

CASE_STATUS: dict[str, str] = {
    "new": "待研判",
    "reviewed": "研判通过",
    "suppressed": "误报抑制",
    "pushed": "已推送",
    "acked": "已接单",
    "resolved": "待核销",
    "verified": "已核销",
    "rejected": "回退整改",
    "escalated": "已升级",
    "closed": "已关闭",
}

OPEN_CASE_STATUSES: tuple[str, ...] = ("new", "reviewed", "pushed", "acked", "resolved", "escalated", "rejected")


def spec(event_type: str) -> EventSpec:
    return EVENT_SPECS[event_type]


def level_color(level: str) -> str:
    return str(LEVELS.get(level, {}).get("color", "#6b7280"))


def roles_for(level: str, event_type: str) -> tuple[str, ...]:
    """分级推送路由: 事件指定角色 ∪ 当前等级的应有受众 (保序去重).

    立案时等级=事件基线, 并集退化为 spec.roles;
    升级后等级角色并入 (如 overflow 升 P0 -> 保洁 + 物业 + 网格员),
    否则"升级"只升了标签不扩通知面, LEVELS.roles 形同虚设.
    """
    out: list[str] = list(spec(event_type).roles)
    for role in LEVELS.get(level, {}).get("roles") or ():
        if role not in out:
            out.append(role)
    return tuple(out)


def next_level(level: str) -> str:
    order = ["P2", "P1", "P0"]
    idx = order.index(level) if level in order else 0
    return order[min(idx + 1, len(order) - 1)]
