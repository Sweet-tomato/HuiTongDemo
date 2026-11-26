"""按业务层拆分的 FastAPI 路由模块。

各模块只依赖 app.api.deps 的共享 helper，不互相 import；
聚合入口 app/api/api.py 按原注册顺序 include_router，保证路由匹配优先级不变。
"""
