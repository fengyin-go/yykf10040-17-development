"""材料送货补录、批次追溯、装车交接与对账待办接口。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Query

from app.services.material_flow import FlowError, material_flow

router = APIRouter(prefix="/api/material-flow", tags=["材料交接流程"])


def _error(exc: Exception) -> dict[str, Any]:
    return {"ok": False, "message": str(exc), "entry": None}


@router.post("/delivery-supplement")
def supplement_delivery(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """按供应商送货单明细补录到货批次，生成进场补录凭据。"""
    try:
        return material_flow.supplement_delivery(payload)
    except FlowError as exc:
        return _error(exc)
    except (TypeError, ValueError) as exc:
        return _error(FlowError(f"送货单数据无法解析：{exc}"))


@router.post("/delivery-import")
def import_delivery(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """送货单导入别名：支持单条明细或 ``lines`` 批量明细。"""
    try:
        return material_flow.supplement_delivery(payload)
    except FlowError as exc:
        return _error(exc)
    except (TypeError, ValueError) as exc:
        return _error(FlowError(f"送货单数据无法解析：{exc}"))


@router.get("/delivery-lines")
def list_delivery_lines(
    supplier: str | None = Query(default=None),
    delivery_no: str | None = Query(default=None),
    line_no: str | None = Query(default=None),
) -> dict[str, Any]:
    items = material_flow.list_delivery_lines()
    if supplier:
        items = [row for row in items if supplier.casefold() in str(row.get("supplier", "")).casefold()]
    if delivery_no:
        items = [row for row in items if delivery_no.casefold() in str(row.get("delivery_no", "")).casefold()]
    if line_no:
        items = [row for row in items if line_no.casefold() in str(row.get("line_no", "")).casefold()]
    items.sort(key=lambda row: int(row.get("id", 0)), reverse=True)
    return {"ok": True, "items": items, "total": len(items)}


@router.get("/batches")
def list_batches() -> dict[str, Any]:
    batches = material_flow.batch_snapshots()
    return {"ok": True, "items": batches, "total": len(batches)}


@router.get("/trace")
def trace_ticket(
    supplier: str | None = Query(default=None),
    delivery_no: str | None = Query(default=None),
    line_no: str | None = Query(default=None),
    batch_no: str | None = Query(default=None),
    batch_key: str | None = Query(default=None),
) -> dict[str, Any]:
    query = {
        key: value for key, value in {
            "supplier": supplier,
            "delivery_no": delivery_no,
            "line_no": line_no,
            "batch_no": batch_no,
            "batch_key": batch_key,
        }.items() if value is not None
    }
    return material_flow.trace_ticket(query)


@router.post("/loading")
def register_loading(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """登记另一终端已签字的装车记录，并交给对账待办。"""
    try:
        return material_flow.register_loading(payload)
    except FlowError as exc:
        return _error(exc)
    except (TypeError, ValueError) as exc:
        return _error(FlowError(f"装车记录无法解析：{exc}"))


@router.post("/outbound-request")
def create_outbound_request(payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    """申请/办理指定批次出库；余量不足时保存被阻断的申请和原因。"""
    try:
        return material_flow.create_outbound_request(payload)
    except FlowError as exc:
        return _error(exc)
    except (TypeError, ValueError) as exc:
        return _error(FlowError(f"出库申请无法解析：{exc}"))


@router.get("/todos")
def list_todos(status: str | None = Query(default=None)) -> dict[str, Any]:
    todos = material_flow.list_todos(status=status)
    return {"ok": True, "items": todos, "total": len(todos)}


@router.post("/todos/{todo_id}/sync")
def sync_todo(todo_id: int) -> dict[str, Any]:
    """恢复某笔装车交接同步。"""
    try:
        return material_flow.sync_handover(todo_id=todo_id)
    except FlowError as exc:
        return _error(exc)


@router.post("/handover/{outbound_id}/sync")
def sync_handover_by_outbound(outbound_id: int) -> dict[str, Any]:
    """按退场办理号恢复交接同步。"""
    try:
        return material_flow.sync_handover(outbound_id=outbound_id)
    except FlowError as exc:
        return _error(exc)
