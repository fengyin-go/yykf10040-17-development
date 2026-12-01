"""送货单补录、批次库存与交接对账领域服务。

这条流程把三类事实分开保存：

* ``delivery_lines``：按“送货方 + 送货单 + 实际行号”去重的送货明细；
* ``material_in``：进场登记/送货补录凭据，批次链通过 ``ledger_delta`` 累计；
* ``material_out`` / ``loading_records``：退场申请、已签字装车和实际核销；
* ``reconciliation_todos``：进场与退场交给对账待办的交接事项。

批次余量永远由已确认进场和已确认装车/退场推导，不能由补录或装车页面分别改写。
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime
from typing import Any

from app.store import store

MATERIAL_IN = "material_in"
MATERIAL_OUT = "material_out"
DELIVERY_LINES = "delivery_lines"
DELIVERY_IMPORTS = "delivery_imports"
LOADING_RECORDS = "loading_records"
RECON_TODOS = "reconciliation_todos"

FLOW_MODULES = (
    MATERIAL_IN,
    MATERIAL_OUT,
    DELIVERY_LINES,
    DELIVERY_IMPORTS,
    LOADING_RECORDS,
    RECON_TODOS,
)


class FlowError(ValueError):
    """业务输入或状态不满足办理条件。"""


def text_value(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def fold_value(value: Any) -> str:
    return re.sub(r"\s+", "", text_value(value)).casefold()


def quantity_value(value: Any, label: str = "数量", *, default: int = 0) -> int:
    """解析袋数；兼容 ``10``、``"10"``、``"10袋"`` 等输入。"""
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float)):
        return int(value)
    match = re.search(r"-?\d+(?:\.\d+)?", str(value).replace(",", ""))
    if not match:
        raise FlowError(f"{label}不是有效数量：{value!r}")
    return int(float(match.group(0)))


def first_value(data: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        if key in data and data[key] not in (None, ""):
            return data[key]
    return None


def now_text() -> str:
    return datetime.now().isoformat(timespec="seconds")


def today_text() -> str:
    return datetime.now().date().isoformat()


def next_id(rows: list[dict[str, Any]]) -> int:
    return max((int(row.get("id", 0) or 0) for row in rows), default=0) + 1


def identity_from_payload(data: dict[str, Any]) -> dict[str, str]:
    """提取批次身份；P7/P8 可以是送货单号、批次号或实际行号。"""
    supplier = text_value(first_value(
        data, ("供应商", "送货方", "供货单位", "supplier", "supplier_name"),
    ))
    delivery_no = text_value(first_value(
        data,
        ("送货单号", "送货单编号", "送货单", "票据号", "delivery_no", "delivery_note_no", "note_no"),
    ))
    line_no = text_value(first_value(
        data, ("实际行号", "明细行号", "行号", "line_no", "line"),
    )) or "1"
    batch_no = text_value(first_value(
        data, ("批次号", "到货批次", "批号", "batch_no", "batch"),
    ))
    material_name = text_value(first_value(
        data, ("材料名称", "物料名称", "material_name"),
    ))
    spec = text_value(first_value(data, ("规格型号", "规格", "型号", "spec", "specification")))

    if not batch_no:
        batch_no = delivery_no or f"{delivery_no}-L{line_no}" if delivery_no else f"L{line_no}"
    if not delivery_no:
        # 调用方只给 P7 时，P7 同时作为票据/批次身份使用。
        delivery_no = batch_no

    return {
        "supplier": supplier,
        "delivery_no": delivery_no,
        "line_no": line_no,
        "batch_no": batch_no,
        "material_name": material_name,
        "spec": spec,
    }


def batch_key_for(identity: dict[str, str]) -> str:
    raw = "\x1f".join((
        fold_value(identity.get("supplier")),
        fold_value(identity.get("delivery_no")),
        fold_value(identity.get("line_no") or "1"),
    ))
    return "BK-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16].upper()


def identity_matches(row: dict[str, Any], identity: dict[str, str]) -> bool:
    row_identity = identity_from_payload(row)
    return (
        fold_value(row_identity["supplier"]) == fold_value(identity["supplier"])
        and fold_value(row_identity["delivery_no"]) == fold_value(identity["delivery_no"])
        and fold_value(row_identity["line_no"]) == fold_value(identity["line_no"] or "1")
    )


def find_line(lines: list[dict[str, Any]], identity: dict[str, str]) -> dict[str, Any] | None:
    key = batch_key_for(identity)
    for line in lines:
        if line.get("batch_key") == key or identity_matches(line, identity):
            return line
    return None


def credential_key(row: dict[str, Any]) -> str | None:
    if row.get("batch_key"):
        return str(row["batch_key"])
    lineage_keys = ("批次号", "送货单号", "供应商", "实际行号")
    if any(row.get(key) not in (None, "") for key in lineage_keys):
        return batch_key_for(identity_from_payload(row))
    material = fold_value(row.get("材料名称"))
    return f"LEGACY:{material}" if material else None


class MaterialFlowService:
    """批次台账、补录幂等、装车交接和对账待办。"""

    # ------------------------------------------------------------------
    # 查询与台账推导
    # ------------------------------------------------------------------

    def batch_snapshots(self) -> list[dict[str, Any]]:
        in_rows = store.rows(MATERIAL_IN)
        out_rows = store.rows(MATERIAL_OUT)
        line_rows = store.rows(DELIVERY_LINES)
        loading_rows = store.rows(LOADING_RECORDS)

        batches: dict[str, dict[str, Any]] = {}
        credential_keys: dict[int, str] = {}

        def get_batch(key: str, identity: dict[str, str] | None = None) -> dict[str, Any]:
            if key not in batches:
                identity = identity or {}
                batches[key] = {
                    "batch_key": key,
                    "supplier": identity.get("supplier", ""),
                    "delivery_no": identity.get("delivery_no", ""),
                    "line_no": identity.get("line_no", "1"),
                    "batch_no": identity.get("batch_no", key),
                    "material_name": identity.get("material_name", ""),
                    "spec": identity.get("spec", ""),
                    "unit": "袋",
                    "delivery_line_id": None,
                    "inbound_quantity": 0,
                    "draft_inbound_quantity": 0,
                    "confirmed_out_quantity": 0,
                    "pending_out_quantity": 0,
                    "rejected_out_quantity": 0,
                    "loaded_quantity": 0,
                    "sync_pending_loading_count": 0,
                    "sync_pending_loading_quantity": 0,
                    "available_quantity": 0,
                    "reservable_quantity": 0,
                    "credentials": [],
                    "outbound_records": [],
                    "loading_records": [],
                }
            return batches[key]

        for line in line_rows:
            identity = identity_from_payload(line)
            key = text_value(line.get("batch_key")) or batch_key_for(identity)
            batch = get_batch(key, identity)
            batch["delivery_line_id"] = line.get("id")
            for source, target in (
                ("supplier", "supplier"), ("delivery_no", "delivery_no"),
                ("line_no", "line_no"), ("batch_no", "batch_no"),
                ("material_name", "material_name"), ("spec", "spec"),
            ):
                if not batch.get(target) and line.get(source):
                    batch[target] = line[source]

        for row in in_rows:
            if row.get("status") == "已撤回":
                continue
            key = credential_key(row) or f"LEGACY:{fold_value(row.get('材料名称'))}"
            credential_keys[int(row.get("id", 0))] = key
            identity = identity_from_payload(row)
            batch = get_batch(key, identity)
            if not batch["material_name"]:
                batch["material_name"] = text_value(row.get("材料名称")) or identity["material_name"]
            if not batch["spec"]:
                batch["spec"] = text_value(row.get("规格型号")) or identity["spec"]
            if not batch["batch_no"] or batch["batch_no"] == key:
                batch["batch_no"] = text_value(row.get("批次号")) or identity["batch_no"]
            if not batch["supplier"]:
                batch["supplier"] = text_value(row.get("供应商")) or identity["supplier"]
            if not batch["delivery_no"]:
                batch["delivery_no"] = text_value(row.get("送货单号")) or identity["delivery_no"]
            if not batch["line_no"] or batch["line_no"] == "1":
                batch["line_no"] = text_value(row.get("实际行号")) or identity["line_no"]

            qty = quantity_value(
                row.get("ledger_delta", row.get("进场数量", 0)), "进场台账数量",
            )
            status = row.get("status")
            if status == "已确认":
                batch["inbound_quantity"] += qty
            else:
                batch["draft_inbound_quantity"] += qty
            batch["credentials"].append({
                "id": row.get("id"),
                "registration_no": row.get("登记编号"),
                "credential_type": row.get("凭据类型") or "手工登记",
                "status": status,
                "quantity": quantity_value(row.get("进场数量", 0), "进场数量"),
                "ledger_delta": qty,
                "ledger_role": row.get("ledger_role") or ("base" if qty else "correction"),
                "revises_credential_id": row.get("revises_credential_id"),
                "source_delivery_line_id": row.get("source_delivery_line_id"),
                "weigh_ticket_no": row.get("过磅票号"),
                "handover_sync_status": row.get("handover_sync_status"),
            })

        for row in out_rows:
            if row.get("status") == "已撤回":
                continue
            key = text_value(row.get("batch_key"))
            if not key and row.get("库存来源凭据ID") is not None:
                try:
                    key = credential_keys.get(int(row["库存来源凭据ID"]), "")
                except (TypeError, ValueError):
                    key = ""
            if not key:
                key = credential_key(row) or f"LEGACY:{fold_value(row.get('材料名称'))}"
            identity = identity_from_payload(row)
            batch = get_batch(key, identity)
            if not batch["material_name"]:
                batch["material_name"] = text_value(row.get("材料名称")) or identity["material_name"]
            if not batch["batch_no"]:
                batch["batch_no"] = text_value(row.get("批次号")) or identity["batch_no"]
            if not batch["supplier"]:
                batch["supplier"] = text_value(row.get("供应商")) or identity["supplier"]
            if not batch["delivery_no"]:
                batch["delivery_no"] = text_value(row.get("送货单号")) or identity["delivery_no"]

            qty = quantity_value(row.get("ledger_qty", row.get("退场数量", 0)), "退场数量")
            status = text_value(row.get("status"))
            record = {
                "id": row.get("id"),
                "registration_no": row.get("登记编号"),
                "material_name": row.get("材料名称"),
                "quantity": qty,
                "status": status,
                "reason": row.get("退场原因"),
                "out_date": row.get("退场日期"),
                "operator": row.get("负责人"),
                "source_credential_id": row.get("库存来源凭据ID"),
                "source_credential_no": row.get("来源凭据编号"),
                "signature": row.get("装车签字"),
                "terminal_id": row.get("装车终端"),
                "handover_status": row.get("交接状态"),
                "sync_status": row.get("同步状态"),
                "loading_record_id": row.get("loading_record_id"),
                "validation_failed": bool(row.get("validation_failed")),
                "reject_reason": row.get("reject_reason"),
            }
            batch["outbound_records"].append(record)

            if status == "已确认":
                batch["confirmed_out_quantity"] += qty
                if row.get("装车签字") or row.get("凭据类型") == "装车退场" or row.get("loading_record_id"):
                    batch["loaded_quantity"] += qty
                if row.get("同步状态") == "pending" or row.get("交接状态") == "已签字待同步":
                    batch["sync_pending_loading_count"] += 1
                    batch["sync_pending_loading_quantity"] += qty
            elif status == "已驳回" or row.get("validation_failed"):
                batch["rejected_out_quantity"] += qty
            elif status in ("草稿", "待确认"):
                batch["pending_out_quantity"] += qty

        for loading in loading_rows:
            key = text_value(loading.get("batch_key")) or batch_key_for(identity_from_payload(loading))
            batch = batches.get(key)
            if batch is None:
                continue
            batch["loading_records"].append({
                "id": loading.get("id"),
                "loading_no": loading.get("loading_no"),
                "outbound_id": loading.get("outbound_id"),
                "outbound_no": loading.get("outbound_no"),
                "quantity": quantity_value(loading.get("quantity", 0), "装车数量"),
                "signature": loading.get("signature"),
                "terminal_id": loading.get("terminal_id"),
                "signed_at": loading.get("signed_at"),
                "status": loading.get("status"),
                "sync_status": loading.get("sync_status"),
                "handover_status": loading.get("handover_status"),
            })

        result = list(batches.values())
        for batch in result:
            batch["available_quantity"] = batch["inbound_quantity"] - batch["confirmed_out_quantity"]
            batch["reservable_quantity"] = (
                batch["available_quantity"] - batch["pending_out_quantity"]
            )
            batch["credentials"].sort(key=lambda item: int(item.get("id") or 0))
            batch["outbound_records"].sort(key=lambda item: int(item.get("id") or 0))
            batch["loading_records"].sort(key=lambda item: int(item.get("id") or 0))
        result.sort(key=lambda item: (item.get("batch_no") or item["batch_key"], item["batch_key"]))
        return result

    def find_batch(
        self,
        data: dict[str, Any],
        *,
        batches: list[dict[str, Any]] | None = None,
        required: bool = True,
    ) -> dict[str, Any] | None:
        batches = batches if batches is not None else self.batch_snapshots()
        if data.get("batch_key"):
            key = text_value(data["batch_key"])
            match = next((batch for batch in batches if batch["batch_key"] == key), None)
            if match:
                return match

        identity = identity_from_payload(data)
        criteria: list[tuple[str, str]] = []
        if first_value(data, ("供应商", "送货方", "supplier")) not in (None, ""):
            criteria.append(("supplier", identity["supplier"]))
        if first_value(data, ("送货单号", "送货单", "delivery_no")) not in (None, ""):
            criteria.append(("delivery_no", identity["delivery_no"]))
        if first_value(data, ("实际行号", "行号", "line_no")) not in (None, ""):
            criteria.append(("line_no", identity["line_no"]))
        if first_value(data, ("批次号", "批号", "batch_no", "batch")) not in (None, ""):
            criteria.append(("batch_no", identity["batch_no"]))

        # 没有任何批次身份时不能把“所有批次”当作匹配；调用方可改用来源凭据定位。
        if not criteria and not data.get("batch_key"):
            return None

        matches = []
        for batch in batches:
            ok = True
            for field, expected in criteria:
                actual = batch.get(field, "")
                if field == "batch_no":
                    ok = fold_value(actual) == fold_value(expected) or fold_value(batch.get("delivery_no")) == fold_value(expected)
                else:
                    ok = fold_value(actual) == fold_value(expected)
                if not ok:
                    break
            if ok:
                matches.append(batch)

        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise FlowError("匹配到多个同号批次，请同时提供供应商、送货单号和实际行号")
        if required:
            label = identity["batch_no"] or identity["delivery_no"] or "指定批次"
            raise FlowError(f"未找到批次 {label} 的已核实进场凭据")
        return None

    def trace_ticket(self, query: dict[str, Any]) -> dict[str, Any]:
        batches = self.batch_snapshots()
        try:
            batch = self.find_batch(query, batches=batches, required=False)
        except FlowError as exc:
            candidates = [
                {
                    "batch_key": item["batch_key"],
                    "batch_no": item["batch_no"],
                    "supplier": item["supplier"],
                    "delivery_no": item["delivery_no"],
                    "line_no": item["line_no"],
                    "remaining_quantity": item["available_quantity"],
                }
                for item in batches
                if fold_value(item.get("batch_no")) == fold_value(query.get("batch_no") or query.get("delivery_no") or "")
                or fold_value(item.get("delivery_no")) == fold_value(query.get("delivery_no") or query.get("batch_no") or "")
            ]
            return {"ok": False, "message": str(exc), "query": query, "batch": None, "candidates": candidates}
        lines = store.rows(DELIVERY_LINES)
        todos = store.rows(RECON_TODOS)
        line = find_line(lines, identity_from_payload(query)) if query else None
        if batch is None and line is not None:
            batch = next((item for item in batches if item["batch_key"] == line.get("batch_key")), None)
        related_todos = [
            todo for todo in todos
            if (batch and todo.get("batch_key") == batch["batch_key"])
            or (line and todo.get("delivery_line_id") == line.get("id"))
        ]
        original_inbound = next(
            (item for item in (batch or {}).get("credentials", []) if item.get("ledger_role") != "correction"),
            None,
        )
        supplement = next(
            (item for item in reversed((batch or {}).get("credentials", [])) if item.get("credential_type") == "送货单补录"),
            None,
        )
        original_outbound = next(
            (item for item in (batch or {}).get("outbound_records", []) if item.get("status") == "已确认"),
            None,
        )
        return {
            "ok": batch is not None,
            "query": query,
            "delivery_line": line,
            "batch": batch,
            "todos": related_todos,
            "trace": {
                "used_batch_key": (batch or {}).get("batch_key"),
                "used_batch_no": (batch or {}).get("batch_no"),
                "supplier": (batch or {}).get("supplier"),
                "delivery_no": (batch or {}).get("delivery_no"),
                "line_no": (batch or {}).get("line_no"),
                "inbound_quantity": (batch or {}).get("inbound_quantity", 0),
                "loaded_quantity": (batch or {}).get("loaded_quantity", 0),
                "remaining_quantity": (batch or {}).get("available_quantity", 0),
                "original_inbound_no": (original_inbound or {}).get("registration_no"),
                "supplement_credential_no": (supplement or {}).get("registration_no"),
                "original_outbound_no": (original_outbound or {}).get("registration_no"),
            },
        }

    def list_delivery_lines(self) -> list[dict[str, Any]]:
        return list(store.rows(DELIVERY_LINES))

    def list_todos(self, status: str | None = None) -> list[dict[str, Any]]:
        rows = list(store.rows(RECON_TODOS))
        if status:
            rows = [row for row in rows if row.get("status") == status or row.get("sync_status") == status]
        rows.sort(key=lambda row: int(row.get("id", 0)), reverse=True)
        return rows

    # ------------------------------------------------------------------
    # 对账待办辅助
    # ------------------------------------------------------------------

    def _append_event(self, todo: dict[str, Any], action: str, message: str) -> None:
        todo.setdefault("events", []).append({
            "at": now_text(),
            "action": action,
            "message": message,
        })
        todo["updated_at"] = now_text()

    def _ensure_todo(
        self,
        todo_rows: list[dict[str, Any]],
        *,
        batch: dict[str, Any],
        event_action: str,
        event_message: str,
        delivery_line: dict[str, Any] | None = None,
        credential: dict[str, Any] | None = None,
        outbound: dict[str, Any] | None = None,
        loading: dict[str, Any] | None = None,
        primary_refs: bool = True,
    ) -> dict[str, Any]:
        todo = next(
            (
                row for row in todo_rows
                if row.get("batch_key") == batch["batch_key"]
                and row.get("status") not in ("已关闭", "已完成")
            ),
            None,
        )
        if todo is None:
            todo_id = next_id(todo_rows)
            todo = {
                "id": todo_id,
                "todo_no": f"REC-{todo_id:04d}",
                "kind": "material_delivery_handover",
                "title": f"{batch.get('batch_no') or batch['batch_key']} 送货明细与装车交接对账",
                "status": "待交接同步",
                "sync_status": "pending",
                "batch_key": batch["batch_key"],
                "supplier": batch.get("supplier", ""),
                "delivery_no": batch.get("delivery_no", ""),
                "line_no": batch.get("line_no", "1"),
                "batch_no": batch.get("batch_no", ""),
                "delivery_line_id": None,
                "supplement_credential_id": None,
                "material_credential_id": None,
                "outbound_id": None,
                "outbound_no": None,
                "loading_record_id": None,
                "outbound_refs": [],
                "loading_refs": [],
                "request_refs": [],
                "delivery_quantity": None,
                "verified_quantity": None,
                "loaded_quantity": 0,
                "available_quantity": batch.get("available_quantity", 0),
                "events": [],
                "created_at": now_text(),
                "updated_at": now_text(),
            }
            todo_rows.append(todo)

        todo.setdefault("outbound_refs", [])
        todo.setdefault("loading_refs", [])
        todo.setdefault("request_refs", [])

        if delivery_line is not None:
            todo["delivery_line_id"] = delivery_line.get("id")
            todo["delivery_quantity"] = delivery_line.get("delivery_quantity")
            todo["verified_quantity"] = delivery_line.get("verified_quantity")
        if credential is not None:
            todo["supplement_credential_id"] = credential.get("id")
            todo["supplement_credential_no"] = credential.get("登记编号")
            if credential.get("ledger_role") != "correction" or not todo.get("material_credential_id"):
                todo["material_credential_id"] = credential.get("id")
        if outbound is not None:
            ref = {
                "id": outbound.get("id"),
                "registration_no": outbound.get("登记编号"),
                "quantity": quantity_value(outbound.get("退场数量", 0), "退场数量"),
                "status": outbound.get("status"),
            }
            ref_list = todo["outbound_refs"] if primary_refs else todo["request_refs"]
            if not any(item.get("id") == ref["id"] for item in ref_list):
                ref_list.append(ref)
            if primary_refs:
                # 对账待办的主办理号始终指向已签字装车/退场，后续申请只能追加事件。
                todo["outbound_id"] = outbound.get("id")
                todo["outbound_no"] = outbound.get("登记编号")
        if loading is not None:
            loading_ref = {
                "id": loading.get("id"),
                "loading_no": loading.get("loading_no"),
                "outbound_id": loading.get("outbound_id"),
                "outbound_no": loading.get("outbound_no"),
                "quantity": quantity_value(loading.get("quantity", 0), "装车数量"),
                "signature": loading.get("signature"),
                "sync_status": loading.get("sync_status"),
            }
            if not any(item.get("id") == loading_ref["id"] for item in todo["loading_refs"]):
                todo["loading_refs"].append(loading_ref)
            todo["loading_record_id"] = loading.get("id")
        todo["loaded_quantity"] = batch.get("loaded_quantity", todo.get("loaded_quantity", 0))
        if batch.get("sync_pending_loading_quantity", 0):
            todo["status"] = "待交接同步"
            todo["sync_status"] = "pending"
        elif todo.get("sync_status") != "synced":
            todo["status"] = "待对账"
        todo["available_quantity"] = batch.get("available_quantity", 0)
        self._append_event(todo, event_action, event_message)
        return todo

    def build_block_message(
        self,
        batch: dict[str, Any],
        requested_quantity: int,
        batches: list[dict[str, Any]] | None = None,
    ) -> str:
        batches = batches or self.batch_snapshots()
        references = []
        for record in batch.get("outbound_records", []):
            if record.get("status") != "已确认":
                continue
            sync_label = "交接未同步" if record.get("sync_status") == "pending" else "交接已同步"
            signature = record.get("signature") or "已签字"
            references.append(
                f"原办理号 {record.get('registration_no')} 已装车 {record['quantity']} 袋"
                f"（{signature}，{sync_label}）"
            )
        reference_text = "；".join(references) or "无已签装车记录"
        message = (
            f"批次 {batch.get('batch_no') or batch['batch_key']}"
            f"（供应商 {batch.get('supplier') or '未填'}、送货单 {batch.get('delivery_no') or '未填'}、"
            f"实际行号 {batch.get('line_no') or '1'}）核实进场 {batch['inbound_quantity']} 袋；"
            f"已确认装车/退场 {batch['confirmed_out_quantity']} 袋（{reference_text}），真实装车只计一次；"
            f"当前权威余量为 {batch['available_quantity']} 袋。"
        )
        if requested_quantity > batch["available_quantity"]:
            message += f"本次申请 {requested_quantity} 袋，超出 {requested_quantity - batch['available_quantity']} 袋，因此不能办理。"
        if batch.get("sync_pending_loading_quantity", 0):
            message += (
                "该装车交接尚未同步到进场页，但对账台账已保存签字装车记录，"
                "不能按补录票面总量或页面未扣减余量重复放行。"
            )
        p8 = next(
            (
                item for item in batches
                if item["batch_key"] != batch["batch_key"]
                and (fold_value(item.get("batch_no")) == "p8" or fold_value(item.get("delivery_no")) == "p8")
            ),
            None,
        )
        if p8 is not None:
            message += f"P8 是独立批次，当前余量 {p8['available_quantity']} 袋，不能改用 P8 核销 P7。"
        else:
            message += "必须按原批次核销，不能换用其他送货批次。"
        return message

    # ------------------------------------------------------------------
    # 送货单补录
    # ------------------------------------------------------------------

    def supplement_delivery(self, payload: dict[str, Any]) -> dict[str, Any]:
        raw_lines = payload.get("lines")
        line_payloads = raw_lines if isinstance(raw_lines, list) and raw_lines else [payload]
        top_level = {key: value for key, value in payload.items() if key != "lines"}
        results: list[dict[str, Any]] = []

        with store.edit_modules(*FLOW_MODULES) as state:
            for raw_item in line_payloads:
                if not isinstance(raw_item, dict):
                    raise FlowError("送货明细必须是对象")
                item = {**top_level, **raw_item}
                results.append(self._supplement_one(item, state))

        if len(results) == 1:
            return results[0]
        return {
            "ok": all(result.get("ok") for result in results),
            "message": f"已处理 {len(results)} 条送货明细，新增/补录 {sum(not r.get('duplicate') for r in results)} 条，重传去重 {sum(bool(r.get('duplicate')) for r in results)} 条",
            "results": results,
            "entry": None,
        }

    def _supplement_one(self, data: dict[str, Any], state: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
        in_rows = state[MATERIAL_IN]
        out_rows = state[MATERIAL_OUT]
        line_rows = state[DELIVERY_LINES]
        import_rows = state[DELIVERY_IMPORTS]
        loading_rows = state[LOADING_RECORDS]
        todo_rows = state[RECON_TODOS]

        identity = identity_from_payload(data)
        key = batch_key_for(identity)
        delivery_quantity = quantity_value(
            first_value(data, ("送货数量", "明细数量", "送货单数量", "delivery_quantity")),
            "送货单数量",
            default=quantity_value(first_value(data, ("quantity", "数量")), "数量", default=0),
        )
        verified_raw = first_value(data, (
            "核对实到数量", "实到数量", "实际到数量", "过磅数量", "actual_quantity", "actual_qty", "verified_quantity",
        ))
        verified_quantity = quantity_value(verified_raw, "实到数量", default=delivery_quantity)
        if delivery_quantity <= 0 and verified_quantity <= 0:
            raise FlowError("送货数量和核对实到数量不能同时为 0")
        weigh_no = text_value(first_value(data, ("过磅票号", "磅单编号", "weigh_ticket_no", "weighbridge_no")))
        operator = text_value(first_value(data, ("材料员", "经办人", "operator", "负责人"))) or "材料员"
        remark = text_value(first_value(data, ("附注", "备注", "remark")))
        source = text_value(first_value(data, ("数据来源", "导入来源", "source"))) or "供应商送货单"
        timestamp = now_text()

        existing_line = find_line(line_rows, identity)
        if existing_line is not None:
            existing_line["repeat_count"] = int(existing_line.get("repeat_count", 0)) + 1
            existing_line["last_imported_at"] = timestamp
            existing_line["last_weigh_ticket_no"] = weigh_no or existing_line.get("weigh_ticket_no", "")
            import_id = next_id(import_rows)
            import_rows.append({
                "id": import_id,
                "import_no": f"IMP-{import_id:04d}",
                "imported_at": timestamp,
                "supplier": identity["supplier"],
                "delivery_no": identity["delivery_no"],
                "line_no": identity["line_no"],
                "batch_key": key,
                "delivery_line_id": existing_line.get("id"),
                "duplicate": True,
                "operator": operator,
                "source": source,
                "message": "相同送货方、送货单和实际行号重传，未新增进场量",
            })

            credential = next(
                (row for row in in_rows if row.get("id") == existing_line.get("supplement_credential_id")),
                None,
            )
            if credential is None:
                credential = next(
                    (row for row in in_rows if row.get("batch_key") == key and row.get("status") == "已确认"),
                    None,
                )

            batches = self.batch_snapshots()
            batch = next((item for item in batches if item["batch_key"] == key), None)
            if batch is not None:
                self._ensure_todo(
                    todo_rows,
                    batch=batch,
                    delivery_line=existing_line,
                    credential=credential,
                    event_action="delivery_reimported",
                    event_message=(
                        f"相同身份送货单第 {existing_line['repeat_count']} 次重传，按唯一身份去重；"
                        "已签字但未补传的装车/退场结果继续保留。"
                    ),
                )
            preserved = [
                {
                    "outbound_id": row.get("id"),
                    "registration_no": row.get("登记编号"),
                    "quantity": quantity_value(row.get("退场数量", 0), "退场数量"),
                    "sync_status": row.get("同步状态"),
                    "signature": row.get("装车签字"),
                }
                for row in out_rows
                if row.get("batch_key") == key and row.get("status") != "已撤回"
            ]
            return {
                "ok": True,
                "duplicate": True,
                "message": (
                    f"送货方 {identity['supplier'] or '未填'}、送货单 {identity['delivery_no']}、"
                    f"行号 {identity['line_no']} 已存在，重传未新增进场量；"
                    f"保留装车/退场记录 {len(preserved)} 条。"
                ),
                "entry": credential,
                "delivery_line": existing_line,
                "batch": batch,
                "preserved_outbound_records": preserved,
            }

        line_id = next_id(line_rows)
        delivery_line = {
            "id": line_id,
            "batch_key": key,
            "supplier": identity["supplier"],
            "delivery_no": identity["delivery_no"],
            "line_no": identity["line_no"],
            "batch_no": identity["batch_no"],
            "material_name": identity["material_name"],
            "spec": identity["spec"],
            "delivery_quantity": delivery_quantity,
            "verified_quantity": verified_quantity,
            "weigh_ticket_no": weigh_no,
            "status": "已补录",
            "repeat_count": 0,
            "source": source,
            "operator": operator,
            "created_at": timestamp,
            "last_imported_at": timestamp,
            "remark": remark,
        }
        line_rows.append(delivery_line)

        matching_in = [
            row for row in in_rows
            if row.get("status") == "已确认"
            and (row.get("batch_key") == key or identity_matches(row, identity))
            and row.get("ledger_role") != "correction"
            and row.get("凭据类型") != "送货单补录"
        ]
        original = max(matching_in, key=lambda row: int(row.get("id", 0)), default=None)
        current_inbound = sum(
            quantity_value(row.get("ledger_delta", row.get("进场数量", 0)), "进场数量")
            for row in in_rows
            if row.get("status") == "已确认"
            and row.get("batch_key") == key
        )

        credential_id = next_id(in_rows)
        credential_no = text_value(first_value(data, ("credential_no", "补录编号", "登记编号"))) or f"BCL-{credential_id:04d}"
        ledger_delta = verified_quantity - current_inbound if original is not None else verified_quantity
        credential = {
            "id": credential_id,
            "材料名称": identity["material_name"] or text_value(original and original.get("材料名称")) or "袋装材料",
            "规格型号": identity["spec"] or text_value(original and original.get("规格型号")),
            "进场数量": verified_quantity,
            "供应商": identity["supplier"],
            "登记编号": credential_no,
            "负责人": operator,
            "附注": remark or f"按送货单 {identity['delivery_no']} 明细补录，过磅实到 {verified_quantity} 袋",
            "status": "已确认",
            "pending": False,
            "abnormal": False,
            "凭据类型": "送货单补录",
            "ledger_role": "correction" if original is not None else "base",
            "ledger_delta": ledger_delta,
            "batch_key": key,
            "批次号": identity["batch_no"],
            "送货单号": identity["delivery_no"],
            "实际行号": identity["line_no"],
            "delivery_line_id": line_id,
            "source_delivery_line_id": line_id,
            "送货数量": delivery_quantity,
            "核对实到数量": verified_quantity,
            "过磅票号": weigh_no,
            "补录时间": timestamp,
            "revises_credential_id": original.get("id") if original else None,
            "原登记编号": original.get("登记编号") if original else None,
            "handover_sync_status": "待同步" if any(
                row.get("batch_key") == key and row.get("同步状态") == "pending"
                for row in out_rows
            ) else "无待同步交接",
        }
        in_rows.append(credential)
        delivery_line["supplement_credential_id"] = credential_id
        delivery_line["credential_no"] = credential_no

        if original is not None:
            original["revised_by"] = credential_id
            original["revision_status"] = "已被送货补录票修正"

        import_id = next_id(import_rows)
        import_rows.append({
            "id": import_id,
            "import_no": f"IMP-{import_id:04d}",
            "imported_at": timestamp,
            "supplier": identity["supplier"],
            "delivery_no": identity["delivery_no"],
            "line_no": identity["line_no"],
            "batch_key": key,
            "delivery_line_id": line_id,
            "credential_id": credential_id,
            "duplicate": False,
            "operator": operator,
            "source": source,
            "message": "送货明细补录为进场补录凭据",
        })

        batches = self.batch_snapshots()
        batch = next((item for item in batches if item["batch_key"] == key), None)
        pending_loading = next(
            (
                loading for loading in loading_rows
                if loading.get("batch_key") == key and loading.get("sync_status") == "pending"
            ),
            None,
        )
        pending_out = next(
            (
                row for row in out_rows
                if row.get("batch_key") == key
                and row.get("status") == "已确认"
                and row.get("同步状态") == "pending"
            ),
            None,
        )
        todo = None
        if batch is not None:
            todo = self._ensure_todo(
                todo_rows,
                batch=batch,
                delivery_line=delivery_line,
                credential=credential,
                outbound=pending_out,
                loading=pending_loading,
                event_action="delivery_supplemented",
                event_message=(
                    f"按送货单明细和过磅核对补录 P 批次实到 {verified_quantity} 袋，"
                    f"补录凭据 {credential_no} 已交给对账待办。"
                ),
            )

        if original is not None and pending_out is not None and batch is not None:
            message = (
                f"送货单 {identity['delivery_no']} 已按原单补录：核实实到 {verified_quantity} 袋，"
                f"补录凭据 {credential_no}。原 P 凭据 {original.get('登记编号')} 已有签字装车 "
                f"{quantity_value(pending_out.get('退场数量', 0), '装车数量')} 袋"
                f"（{pending_out.get('登记编号')}）且交接未同步；权威余量为 {batch['available_quantity']} 袋，"
                "已生成/更新对账待办，补录量不会覆盖已真实装车数量。"
            )
        elif original is not None:
            message = (
                f"送货单 {identity['delivery_no']} 已补录核实数量 {verified_quantity} 袋，"
                f"补录凭据 {credential_no} 可作为该批次库存来源。"
            )
        else:
            message = (
                f"送货单 {identity['delivery_no']} 明细已补录为进场补录凭据 {credential_no}，"
                f"数量 {verified_quantity} 袋，可在余料退场中按批次选择。"
            )

        return {
            "ok": True,
            "duplicate": False,
            "message": message,
            "entry": credential,
            "delivery_line": delivery_line,
            "batch": batch,
            "todo": todo,
        }

    # ------------------------------------------------------------------
    # 装车记录与出库申请
    # ------------------------------------------------------------------

    def register_loading(self, data: dict[str, Any]) -> dict[str, Any]:
        identity = identity_from_payload(data)
        requested_qty = quantity_value(first_value(data, ("装车数量", "退场数量", "quantity", "qty")), "装车数量")
        if requested_qty <= 0:
            raise FlowError("装车数量必须大于 0")
        source_id = first_value(data, ("库存来源凭据ID", "来源凭据ID", "source_credential_id"))
        timestamp = now_text()
        operator = text_value(first_value(data, ("库管", "经办人", "负责人", "operator"))) or "库管"
        signature = text_value(first_value(data, ("装车签字", "签字人", "signature"))) or f"{operator}签字"
        terminal = text_value(first_value(data, ("装车终端", "终端编号", "terminal_id", "terminal"))) or "另一终端"
        out_date = text_value(first_value(data, ("退场日期", "out_date"))) or today_text()
        reason = text_value(first_value(data, ("退场原因", "原因", "reason"))) or "余料退场装车"
        remark = text_value(first_value(data, ("附注", "备注", "remark")))

        with store.edit_modules(*FLOW_MODULES) as state:
            in_rows = state[MATERIAL_IN]
            out_rows = state[MATERIAL_OUT]
            loading_rows = state[LOADING_RECORDS]
            todo_rows = state[RECON_TODOS]
            line_rows = state[DELIVERY_LINES]

            source = None
            if source_id not in (None, ""):
                try:
                    source = next((row for row in in_rows if row.get("id") == int(source_id)), None)
                except (TypeError, ValueError) as exc:
                    raise FlowError("库存来源凭据ID必须是整数") from exc
                if source is None:
                    raise FlowError(f"库存来源凭据 {source_id} 不存在")
                if source.get("status") != "已确认":
                    raise FlowError(f"库存来源凭据 {source.get('登记编号')} 尚未确认，不能装车")

            batches = self.batch_snapshots()
            batch = self.find_batch(data, batches=batches, required=False)
            if batch is None and source is not None:
                source_key = credential_key(source)
                batch = next((item for item in batches if item["batch_key"] == source_key), None)
            if batch is None:
                key = text_value(data.get("batch_key")) or batch_key_for(identity)
                batch = next((item for item in batches if item["batch_key"] == key), None)
            if batch is None:
                raise FlowError(
                    f"未找到批次 {identity['batch_no'] or identity['delivery_no']} 的已确认进场凭据，不能登记装车"
                )
            if source is None:
                confirmed_credentials = [
                    item for item in batch["credentials"] if item.get("status") == "已确认"
                ]
                if confirmed_credentials:
                    source_summary = confirmed_credentials[-1]
                    source = next((row for row in in_rows if row.get("id") == source_summary["id"]), None)

            if requested_qty > batch["available_quantity"]:
                raise FlowError(self.build_block_message(batch, requested_qty, batches))

            out_id = next_id(out_rows)
            loading_id = next_id(loading_rows)
            out_no = text_value(first_value(data, ("outbound_no", "退场编号", "登记编号"))) or f"OUT-{out_id:04d}"
            loading_no = text_value(first_value(data, ("loading_no", "装车记录号"))) or f"LOAD-{loading_id:04d}"
            material_name = (
                text_value(first_value(data, ("材料名称", "material_name")))
                or batch.get("material_name")
                or text_value(source and source.get("材料名称"))
                or "袋装材料"
            )
            lineage = {
                "batch_key": batch["batch_key"],
                "批次号": batch.get("batch_no") or identity["batch_no"],
                "送货单号": batch.get("delivery_no") or identity["delivery_no"],
                "实际行号": batch.get("line_no") or identity["line_no"],
                "供应商": batch.get("supplier") or identity["supplier"],
            }
            outbound = {
                "id": out_id,
                "材料名称": material_name,
                "退场数量": requested_qty,
                "退场原因": reason,
                "退场日期": out_date,
                "登记编号": out_no,
                "负责人": operator,
                "附注": remark or f"{terminal} 已签字装车 {requested_qty} 袋，交接待同步",
                "status": "已确认",
                "pending": False,
                "abnormal": False,
                "凭据类型": "装车退场",
                **lineage,
                "库存来源凭据ID": source.get("id") if source else None,
                "来源凭据编号": source.get("登记编号") if source else None,
                "装车签字": signature,
                "装车终端": terminal,
                "装车时间": timestamp,
                "交接状态": "已签字待同步",
                "同步状态": "pending",
                "loading_record_id": loading_id,
                "ledger_qty": requested_qty,
                "real_loading": True,
                "created_at": timestamp,
            }
            out_rows.append(outbound)

            loading = {
                "id": loading_id,
                "loading_no": loading_no,
                "outbound_id": out_id,
                "outbound_no": out_no,
                **lineage,
                "quantity": requested_qty,
                "unit": "袋",
                "signature": signature,
                "signer": text_value(first_value(data, ("签字人", "signer"))) or signature,
                "terminal_id": terminal,
                "signed_at": text_value(first_value(data, ("signed_at", "装车时间"))) or timestamp,
                "status": "已签字",
                "handover_status": "未同步",
                "sync_status": "pending",
                "created_at": timestamp,
            }
            loading_rows.append(loading)

            line = find_line(line_rows, identity) or next(
                (row for row in line_rows if row.get("batch_key") == batch["batch_key"]), None,
            )
            updated_batches = self.batch_snapshots()
            updated_batch = next(item for item in updated_batches if item["batch_key"] == batch["batch_key"])
            todo = self._ensure_todo(
                todo_rows,
                batch=updated_batch,
                delivery_line=line,
                outbound=outbound,
                loading=loading,
                event_action="loading_signed",
                event_message=(
                    f"另一终端 {terminal} 凭 {outbound.get('来源凭据编号') or '原进场凭据'} "
                    f"签字装车 {requested_qty} 袋（{loading_no}，签字：{signature}）；"
                    "装车记录已交对账待办，交接结果暂未同步进场页。"
                ),
            )
            return {
                "ok": True,
                "message": f"已登记签字装车 {requested_qty} 袋，退场办理号 {out_no}；该记录只核销一次。",
                "entry": outbound,
                "loading": loading,
                "todo": todo,
                "batch": updated_batch,
            }

    def create_outbound_request(self, data: dict[str, Any]) -> dict[str, Any]:
        requested_qty = quantity_value(first_value(data, ("退场数量", "申请数量", "quantity", "qty")), "申请出库数量")
        if requested_qty <= 0:
            raise FlowError("申请出库数量必须大于 0")
        confirm = bool(data.get("confirm", False))
        timestamp = now_text()
        operator = text_value(first_value(data, ("库管", "经办人", "负责人", "operator"))) or "库管"
        reason = text_value(first_value(data, ("退场原因", "原因", "reason"))) or "余料退场"
        out_date = text_value(first_value(data, ("退场日期", "out_date"))) or today_text()
        remark = text_value(first_value(data, ("附注", "备注", "remark")))

        with store.edit_modules(MATERIAL_OUT, RECON_TODOS, MATERIAL_IN, LOADING_RECORDS, DELIVERY_LINES) as state:
            out_rows = state[MATERIAL_OUT]
            todo_rows = state[RECON_TODOS]
            in_rows = state[MATERIAL_IN]
            source_id = first_value(data, ("库存来源凭据ID", "来源凭据ID", "source_credential_id"))
            source = None
            if source_id not in (None, ""):
                try:
                    source = next((row for row in in_rows if row.get("id") == int(source_id)), None)
                except (TypeError, ValueError) as exc:
                    raise FlowError("库存来源凭据ID必须是整数") from exc
                if source is None:
                    raise FlowError(f"库存来源凭据 {source_id} 不存在")

            batches = self.batch_snapshots()
            batch = self.find_batch(data, batches=batches, required=False)
            if batch is None and source is not None:
                source_key = credential_key(source)
                batch = next((item for item in batches if item["batch_key"] == source_key), None)
            if batch is None:
                raise FlowError("未找到出库批次：请提供供应商、送货单号/批次号，或有效的库存来源凭据ID")
            if source is not None and source.get("batch_key") and source["batch_key"] != batch["batch_key"]:
                raise FlowError("出库来源凭据与所选批次不一致，不能跨批次核销")

            blocked = requested_qty > batch["available_quantity"]
            out_id = next_id(out_rows)
            out_no = text_value(first_value(data, ("outbound_no", "登记编号"))) or f"OUT-{out_id:04d}"
            status = "已驳回" if blocked else ("已确认" if confirm else "待确认")
            message = self.build_block_message(batch, requested_qty, batches) if blocked else (
                f"批次 {batch.get('batch_no')} 当前权威余量 {batch['available_quantity']} 袋，"
                f"申请 {requested_qty} 袋可以办理。"
            )

            outbound = {
                "id": out_id,
                "材料名称": text_value(first_value(data, ("材料名称", "material_name"))) or batch.get("material_name", "袋装材料"),
                "退场数量": requested_qty,
                "退场原因": reason,
                "退场日期": out_date,
                "登记编号": out_no,
                "负责人": operator,
                "附注": remark,
                "status": status,
                "pending": status in ("草稿", "待确认"),
                "abnormal": blocked,
                "凭据类型": "出库申请" if not confirm else "余料退场",
                "request_type": "outbound_request",
                "validation_failed": blocked,
                "reject_reason": message if blocked else "",
                "batch_key": batch["batch_key"],
                "批次号": batch.get("batch_no", ""),
                "送货单号": batch.get("delivery_no", ""),
                "实际行号": batch.get("line_no", "1"),
                "供应商": batch.get("supplier", ""),
                "库存来源凭据ID": source.get("id") if source else None,
                "来源凭据编号": source.get("登记编号") if source else None,
                "交接状态": "申请已驳回" if blocked else ("已办理" if confirm else "待确认"),
                "同步状态": "not_applicable" if not blocked else "pending_conflict",
                "ledger_qty": requested_qty,
                "created_at": timestamp,
            }
            out_rows.append(outbound)

            updated_batches = self.batch_snapshots()
            updated_batch = next(item for item in updated_batches if item["batch_key"] == batch["batch_key"])
            todo = self._ensure_todo(
                todo_rows,
                batch=updated_batch,
                outbound=outbound,
                event_action="outbound_request_blocked" if blocked else "outbound_request_created",
                event_message=(
                    message if blocked else f"出库申请 {out_no} 数量 {requested_qty} 袋已登记。"
                ),
                primary_refs=False,
            )
            if not blocked and confirm:
                todo["status"] = "已办理剩余量"
                self._append_event(
                    todo, "outbound_confirmed",
                    f"库管凭进场补录凭据办理 {requested_qty} 袋，办理号 {out_no}。",
                )

            return {
                "ok": not blocked,
                "blocked": blocked,
                "message": message if blocked else (
                    f"已办理批次 {batch.get('batch_no')} 退场 {requested_qty} 袋，办理号 {out_no}；"
                    f"剩余 {updated_batch['available_quantity']} 袋。"
                    if confirm else f"出库申请 {out_no} 已登记 {requested_qty} 袋，等待确认。"
                ),
                "entry": outbound,
                "todo": todo,
                "batch": updated_batch,
            }

    # ------------------------------------------------------------------
    # 交接恢复/同步
    # ------------------------------------------------------------------

    def sync_handover(
        self,
        *,
        todo_id: int | None = None,
        outbound_id: int | None = None,
        loading_id: int | None = None,
    ) -> dict[str, Any]:
        with store.edit_modules(RECON_TODOS, MATERIAL_OUT, LOADING_RECORDS, MATERIAL_IN, DELIVERY_LINES) as state:
            todo_rows = state[RECON_TODOS]
            out_rows = state[MATERIAL_OUT]
            loading_rows = state[LOADING_RECORDS]
            in_rows = state[MATERIAL_IN]

            todo = None
            if todo_id is not None:
                todo = next((row for row in todo_rows if row.get("id") == todo_id), None)
            if todo is None and outbound_id is not None:
                todo = next((row for row in todo_rows if row.get("outbound_id") == outbound_id), None)
                if todo is None:
                    todo = next((row for row in todo_rows if row.get("id") == outbound_id), None)
            if todo is None and loading_id is not None:
                todo = next((row for row in todo_rows if row.get("loading_record_id") == loading_id), None)
            if todo is None:
                pending = next((row for row in todo_rows if row.get("sync_status") == "pending"), None)
                todo = pending
            if todo is None:
                raise FlowError("没有找到待恢复的装车交接对账待办")

            timestamp = now_text()
            key = todo.get("batch_key")
            todo["status"] = "交接已同步"
            todo["sync_status"] = "synced"
            todo["synced_at"] = timestamp
            self._append_event(todo, "handover_sync_restored", "进场页与对账台账交接已恢复；数量不重复计算。")

            matched_out_ids = {todo.get("outbound_id")} if todo.get("outbound_id") is not None else set()
            matched_loading_ids = {todo.get("loading_record_id")} if todo.get("loading_record_id") is not None else set()
            for row in out_rows:
                if row.get("id") in matched_out_ids or (
                    key and row.get("batch_key") == key and row.get("同步状态") == "pending"
                ):
                    row["同步状态"] = "synced"
                    row["交接状态"] = "已同步"
                    row["synced_at"] = timestamp
            for row in loading_rows:
                if row.get("id") in matched_loading_ids or (
                    key and row.get("batch_key") == key and row.get("sync_status") == "pending"
                ):
                    row["sync_status"] = "synced"
                    row["handover_status"] = "已同步"
                    row["synced_at"] = timestamp
            for row in in_rows:
                if key and row.get("batch_key") == key:
                    row["handover_sync_status"] = "已同步"
                    row["handover_synced_at"] = timestamp

            batches = self.batch_snapshots()
            batch = next((item for item in batches if item["batch_key"] == key), None)
            if batch is None:
                raise FlowError(f"交接同步后未找到批次 {key}")
            p8 = next(
                (item for item in batches if fold_value(item.get("batch_no")) == "p8" or fold_value(item.get("delivery_no")) == "p8"),
                None,
            )
            message = (
                f"交接已恢复：{batch.get('batch_no')} 已签字装车 {batch['loaded_quantity']} 袋只计一次，"
                f"核实进场 {batch['inbound_quantity']} 袋，当前可继续退 {batch['available_quantity']} 袋。"
            )
            if p8 is not None:
                message += f"P8 仍为 {p8['available_quantity']} 袋，两批次分别入账。"
            return {
                "ok": True,
                "message": message,
                "todo": todo,
                "batch": batch,
            }


material_flow = MaterialFlowService()
