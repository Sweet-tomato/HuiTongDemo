"""HTTP 接口层: 按“系统 / 感知 / 边缘 / 智能 / 应用 / 调度 / 总览”分组暴露 REST API.

路由定义已按层拆分到 app/api/routes/ 下各模块；本文件只做聚合，
include_router 的调用顺序与原单文件版本的路由注册顺序一致（FastAPI 按顺序匹配）。
"""
from __future__ import annotations

from fastapi import APIRouter

from app.api.routes import cases, dispatch, edge, intelligence, overview, report, stations, system

router = APIRouter()

# 顺序与原 api.py 完全一致：system(97-229) → stations(235-316) → edge(319-470)
# → intelligence(473-519,792) → cases(522-735) → dispatch(741-786)
# → report(813-859) → overview(862-895)
# 注：reviewer 原在 792 行（dispatch 之后），它是精确路径，不与任何 /{param} 路由冲突，
#     放在 intelligence 模块里提前注册不影响匹配优先级。
router.include_router(system.router)
router.include_router(stations.router)
router.include_router(edge.router)
router.include_router(intelligence.router)
router.include_router(cases.router)
router.include_router(dispatch.router)
router.include_router(report.router)
router.include_router(overview.router)
