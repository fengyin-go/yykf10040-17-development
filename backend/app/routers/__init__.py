"""业务路由汇总：通用资源路由按模块 key 分派，材料交接流程提供专用接口。"""
from __future__ import annotations

from app.routers import material_flow, resource

# 专用流程路由必须先于 /api/{module}/{entry_id} 通配路由注册。
ROUTERS = [material_flow, resource]
