"""HTTP 接口层: 按域拆分在 app/api/routes/ 下, 这里只做聚合以保持原挂载方式不变.

跨模块无路径前缀冲突; 同模块内定义顺序不变, /cases/ledger 与 /cases/export
依旧先于 /cases/{case_id} 注册, 路径参数不会被错误捕获.
"""
from fastapi import APIRouter

from app.api.routes.cases import router as cases_router
from app.api.routes.common import photo_router
from app.api.routes.demo import router as demo_router
from app.api.routes.dispatch import router as dispatch_router
from app.api.routes.edge import router as edge_router
from app.api.routes.overview import router as overview_router
from app.api.routes.reports import router as reports_router
from app.api.routes.stations import router as stations_router
from app.api.routes.system import router as system_router

router = APIRouter()
router.include_router(system_router)
router.include_router(stations_router)
router.include_router(edge_router)
router.include_router(cases_router)
router.include_router(dispatch_router)
router.include_router(reports_router)
router.include_router(overview_router)
router.include_router(demo_router)

__all__ = ["router", "photo_router"]
