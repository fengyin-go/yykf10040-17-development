"""余料退场领域服务：按送货批次校验库存，已签字装车只核销一次。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.material_flow import (
    FlowError,
    batch_key_for,
    identity_from_payload,
    material_flow,
    quantity_value,
)
from app.store import store


class MaterialOutService(BaseModuleService):
    MODULE = "material_out"
    ENTITY = "余料退场"
    OPERATION_TERM = "确认退场"
    LIST_FIELDS = [
        "材料名称",
        "退场数量",
        "退场原因",
        "退场日期",
        "登记编号",
        "批次号",
        "送货单号",
        "实际行号",
        "供应商",
        "库存来源凭据ID",
        "来源凭据编号",
        "装车签字",
        "装车终端",
        "交接状态",
        "同步状态",
        "负责人",
        "附注",
    ]
    REQUIRED_FIELDS = ["材料名称", "退场数量", "退场原因"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回", "已驳回"]
    ACTION_RULES = {"确认退场": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _attach_lineage(self, entry: dict[str, Any], values: dict[str, Any]) -> None:
        source_id = values.get("库存来源凭据ID") or values.get("来源凭据ID") or values.get("source_credential_id")
        if source_id not in (None, ""):
            try:
                source = store.find("material_in", int(source_id))
            except (TypeError, ValueError):
                source = None
            if source is not None:
                entry["库存来源凭据ID"] = source.get("id")
                entry["来源凭据编号"] = source.get("登记编号")
                entry.setdefault("批次号", source.get("批次号"))
                entry.setdefault("送货单号", source.get("送货单号"))
                entry.setdefault("实际行号", source.get("实际行号"))
                entry.setdefault("供应商", source.get("供应商"))
                if source.get("batch_key"):
                    entry["batch_key"] = source["batch_key"]

        identity = identity_from_payload({**values, **entry})
        has_batch_identity = any(
            values.get(key) not in (None, "")
            for key in ("批次号", "送货单号", "实际行号", "供应商", "batch_no", "delivery_no")
        )
        if not entry.get("batch_key") and has_batch_identity:
            entry["batch_key"] = batch_key_for(identity)
            entry.setdefault("批次号", identity["batch_no"])
            entry.setdefault("送货单号", identity["delivery_no"])
            entry.setdefault("实际行号", identity["line_no"])

    def _batch_for_entry(
        self, entry: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        batches = material_flow.batch_snapshots()
        key = entry.get("batch_key")
        if not key and entry.get("库存来源凭据ID") is not None:
            try:
                source = store.find("material_in", int(entry["库存来源凭据ID"]))
            except (TypeError, ValueError):
                source = None
            key = source.get("batch_key") if source else None
        if key:
            batch = next((item for item in batches if item["batch_key"] == key), None)
            if batch is not None:
                return batch, batches
        try:
            return material_flow.find_batch(entry, batches=batches, required=False), batches
        except FlowError:
            return None, batches

    @staticmethod
    def _batch_available(batch: dict[str, Any], entry_id: int | None = None) -> int:
        """按批次计算可办理量；确认动作中的当前单不计入已占用。"""
        used = 0
        for record in batch.get("outbound_records", []):
            if record.get("id") == entry_id:
                continue
            status = record.get("status")
            if status == "已确认":
                used += int(record.get("quantity", 0))
            elif status in ("草稿", "待确认") and not record.get("validation_failed"):
                used += int(record.get("quantity", 0))
        return max(int(batch["inbound_quantity"]) - used, 0)

    def available_quantity(self, material_name: str, exclude_id: int | None = None) -> int:
        """无批次身份的旧记录按材料名汇总；批次记录请使用 ``_batch_available``。"""
        total = 0
        for batch in material_flow.batch_snapshots():
            if batch.get("material_name") != material_name:
                continue
            total += self._batch_available(batch, exclude_id)
        return max(total, 0)

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        entry, missing = super()._create_entry(values)
        if entry is None or missing:
            return entry, missing

        try:
            qty = quantity_value(values.get("退场数量"), "退场数量")
        except FlowError:
            qty = 0
        entry["退场数量"] = qty
        entry["ledger_qty"] = qty
        if not entry.get("登记编号"):
            entry["登记编号"] = f"OUT-{int(entry.get('id', 0)):04d}"
        self._attach_lineage(entry, values)

        material_name = str(values.get("材料名称", ""))
        batch, _ = self._batch_for_entry(entry)
        if batch is not None:
            available = self._batch_available(batch, entry_id=entry["id"])
        else:
            available = self.available_quantity(material_name)
        if available <= 0:
            entry["abnormal"] = True
        return entry, []

    def _conflict_message(self, entry: dict[str, Any], out_qty: int, available: int) -> str:
        batches = material_flow.batch_snapshots()
        batch = None
        if entry.get("batch_key"):
            batch = next((item for item in batches if item["batch_key"] == entry["batch_key"]), None)
        if batch is None and entry.get("库存来源凭据ID") is not None:
            source = store.find("material_in", int(entry["库存来源凭据ID"]))
            source_key = source.get("batch_key") if source else None
            batch = next((item for item in batches if item["batch_key"] == source_key), None)
        if batch is not None:
            return material_flow.build_block_message(batch, out_qty, batches)
        return f"退场量 {out_qty} 超过材料「{entry.get('材料名称')}」可用量 {available}，无法确认退场"

    def _run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        target = self.ACTION_RULES.get(action)
        if target is None:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        if target == "已确认":
            out_qty = quantity_value(entry.get("退场数量", 0), "退场数量")
            batch, batches = self._batch_for_entry(entry)
            if batch is not None:
                available = self._batch_available(batch, entry_id=entry_id)
                if out_qty > available:
                    message = material_flow.build_block_message(batch, out_qty, batches)
                    entry["validation_failed"] = True
                    entry["abnormal"] = True
                    entry["last_validation_error"] = message
                    return None, message
            else:
                available = self.available_quantity(str(entry.get("材料名称", "")), exclude_id=entry_id)
                if out_qty > available:
                    message = self._conflict_message(entry, out_qty, available)
                    entry["validation_failed"] = True
                    entry["abnormal"] = True
                    entry["last_validation_error"] = message
                    return None, message
            entry["validation_failed"] = False
            entry["last_validation_error"] = ""
        entry["status"] = target
        entry["pending"] = target not in ("已确认", self.STATUS_ORDER[-1])
        entry["abnormal"] = action in self.NEGATIVE_ACTIONS
        return entry, f"{self.ENTITY}已{action}"
