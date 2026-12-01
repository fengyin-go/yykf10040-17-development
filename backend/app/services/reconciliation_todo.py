"""对账待办的通用查询服务。

交接动作的跨模块写入口在 ``MaterialFlowService.sync_handover``，
专用接口为 ``/api/material-flow/todos/{todo_id}/sync``；这里仅把
``reconciliation_todos`` 纳入统一资源查询/登记分派。
"""
from __future__ import annotations

from app.services.base import BaseModuleService


class ReconciliationTodoService(BaseModuleService):
    MODULE = "reconciliation_todos"
    ENTITY = "对账待办"
    LIST_FIELDS = [
        "todo_no",
        "title",
        "kind",
        "status",
        "sync_status",
        "batch_no",
        "supplier",
        "delivery_no",
        "line_no",
        "delivery_line_id",
        "supplement_credential_id",
        "outbound_id",
        "outbound_no",
        "loading_record_id",
        "delivery_quantity",
        "verified_quantity",
        "loaded_quantity",
        "available_quantity",
        "created_at",
        "updated_at",
    ]
    REQUIRED_FIELDS = ["todo_no", "title"]
    STATUS_ORDER = ["待交接同步", "待对账", "交接已同步", "已完成", "已关闭"]
    ACTION_RULES: dict[str, str] = {}
    NEGATIVE_ACTIONS: list[str] = []
