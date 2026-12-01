"""材料进场领域服务：手工登记与送货单补录共用进场台账。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.material_flow import (
    batch_key_for,
    identity_from_payload,
    quantity_value,
)


class MaterialInService(BaseModuleService):
    MODULE = "material_in"
    ENTITY = "材料进场"
    OPERATION_TERM = "确认进场"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "材料名称",
        "规格型号",
        "进场数量",
        "供应商",
        "登记编号",
        "批次号",
        "送货单号",
        "实际行号",
        "凭据类型",
        "过磅票号",
        "负责人",
        "附注",
    ]
    REQUIRED_FIELDS = ["材料名称", "规格型号", "进场数量"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认进场": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        entry, missing = super()._create_entry(values)
        if entry is None or missing:
            return entry, missing

        try:
            qty = quantity_value(values.get("进场数量"), "进场数量")
        except ValueError:
            qty = 0
        entry["进场数量"] = qty
        entry["ledger_delta"] = qty
        entry.setdefault("凭据类型", "手工登记")
        if not entry.get("登记编号"):
            entry["登记编号"] = f"MATE-{int(entry.get('id', 0)):04d}"

        identity = identity_from_payload(values)
        has_batch_identity = any(
            values.get(key) not in (None, "")
            for key in ("批次号", "送货单号", "实际行号", "供应商", "batch_no", "delivery_no")
        )
        if values.get("batch_key"):
            entry["batch_key"] = str(values["batch_key"])
        elif has_batch_identity:
            entry["batch_key"] = batch_key_for(identity)
            entry.setdefault("批次号", identity["batch_no"])
            entry.setdefault("送货单号", identity["delivery_no"])
            entry.setdefault("实际行号", identity["line_no"])
        return entry, []
