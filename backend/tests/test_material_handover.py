"""P7/P8 送货补录、未同步装车和批次余量的端到端领域测试。"""
from __future__ import annotations

import os
import tempfile
import unittest

DB_PATH = tempfile.mktemp(suffix=".sqlite3", prefix="material-handover-")
os.environ["WORKBENCH_DB"] = DB_PATH

from app.services.material_flow import material_flow  # noqa: E402
from app.services.material_in import MaterialInService  # noqa: E402
from app.services.material_out import MaterialOutService  # noqa: E402
from app.store import store  # noqa: E402

in_service = MaterialInService()
out_service = MaterialOutService()


def confirmed_in(values: dict) -> dict:
    entry, missing = in_service.create_entry(values)
    assert entry is not None and not missing, missing
    entry, message = in_service.run_action(entry["id"], "确认进场")
    assert entry is not None and entry["status"] == "已确认", message
    return entry


class MaterialHandoverScenarioTest(unittest.TestCase):
    supplier = "华建袋装材料供应商"

    def test_p7_conflict_sync_and_p8_isolation(self) -> None:
        p7 = confirmed_in({
            "材料名称": "袋装水泥",
            "规格型号": "P.O42.5 50kg",
            "进场数量": 8,
            "供应商": self.supplier,
            "登记编号": "MATE-P7-INIT",
            "批次号": "P7",
            "送货单号": "P7",
            "实际行号": "1",
            "负责人": "材料员",
        })
        p8 = confirmed_in({
            "材料名称": "袋装水泥",
            "规格型号": "P.O42.5 50kg",
            "进场数量": 6,
            "供应商": self.supplier,
            "登记编号": "MATE-P8-INIT",
            "批次号": "P8",
            "送货单号": "P8",
            "实际行号": "1",
            "负责人": "材料员",
        })

        loaded = material_flow.register_loading({
            "供应商": self.supplier,
            "送货单号": "P7",
            "实际行号": "1",
            "批次号": "P7",
            "材料名称": "袋装水泥",
            "quantity": 2,
            "source_credential_id": p7["id"],
            "outbound_no": "OUT-P7-LOADED-2",
            "signature": "装车司机与库管双签字",
            "terminal_id": "terminal-B",
            "operator": "另一终端库管",
            "out_date": "2026-12-01",
        })
        self.assertTrue(loaded["ok"], loaded.get("message"))
        self.assertEqual(loaded["batch"]["inbound_quantity"], 8)
        self.assertEqual(loaded["batch"]["confirmed_out_quantity"], 2)
        self.assertEqual(loaded["batch"]["available_quantity"], 6)
        self.assertEqual(loaded["batch"]["sync_pending_loading_quantity"], 2)

        supplement = material_flow.supplement_delivery({
            "supplier": self.supplier,
            "delivery_no": "P7",
            "line_no": "1",
            "batch_no": "P7",
            "material_name": "袋装水泥",
            "spec": "P.O42.5 50kg",
            "delivery_quantity": 8,
            "actual_quantity": 10,
            "weigh_ticket_no": "WB-P7-20261201",
            "credential_no": "BCL-P7-WEIGH-10",
            "operator": "材料员",
        })
        self.assertTrue(supplement["ok"], supplement.get("message"))
        self.assertFalse(supplement["duplicate"])
        self.assertEqual(supplement["entry"]["进场数量"], 10)
        self.assertEqual(supplement["entry"]["ledger_delta"], 2)
        self.assertEqual(supplement["entry"]["revises_credential_id"], p7["id"])
        self.assertEqual(supplement["batch"]["inbound_quantity"], 10)
        self.assertEqual(supplement["batch"]["confirmed_out_quantity"], 2)
        self.assertEqual(supplement["batch"]["available_quantity"], 8)
        todo_id = supplement["todo"]["id"]

        # 相同送货方、送货单、实际行号重传：不得新增进场量，并保留未补传装车。
        duplicate = material_flow.supplement_delivery({
            "supplier": self.supplier,
            "delivery_no": "P7",
            "line_no": "1",
            "batch_no": "P7",
            "material_name": "袋装水泥",
            "delivery_quantity": 8,
            "actual_quantity": 10,
            "weigh_ticket_no": "WB-P7-20261201",
            "credential_no": "BCL-P7-WEIGH-10",
        })
        self.assertTrue(duplicate["duplicate"])
        p7_credentials = [
            row for row in store.rows("material_in")
            if row.get("batch_key") == supplement["batch"]["batch_key"]
        ]
        self.assertEqual(len(p7_credentials), 2)
        self.assertEqual(len(duplicate["preserved_outbound_records"]), 1)
        self.assertEqual(
            duplicate["preserved_outbound_records"][0]["registration_no"],
            "OUT-P7-LOADED-2",
        )
        loading_row = next(row for row in store.rows("loading_records") if row["id"] == loaded["loading"]["id"])
        self.assertEqual(loading_row["sync_status"], "pending")

        # 交接未同步时申请 9 袋：权威余量只有 8，必须说明原因并留下被驳回办理号。
        request9 = material_flow.create_outbound_request({
            "supplier": self.supplier,
            "delivery_no": "P7",
            "line_no": "1",
            "batch_no": "P7",
            "material_name": "袋装水泥",
            "quantity": 9,
            "source_credential_id": supplement["entry"]["id"],
            "outbound_no": "OUT-P7-REQUEST-9",
            "operator": "库管",
        })
        self.assertFalse(request9["ok"])
        self.assertTrue(request9["blocked"])
        self.assertEqual(request9["entry"]["status"], "已驳回")
        self.assertEqual(request9["entry"]["登记编号"], "OUT-P7-REQUEST-9")
        self.assertIn("当前权威余量为 8 袋", request9["message"])
        self.assertIn("申请 9 袋，超出 1 袋", request9["message"])
        self.assertIn("OUT-P7-LOADED-2", request9["message"])
        self.assertIn("不能改用 P8", request9["message"])
        self.assertEqual(request9["batch"]["available_quantity"], 8)
        todo_after_request9 = next(
            row for row in store.rows("reconciliation_todos") if row["id"] == todo_id
        )
        self.assertEqual(todo_after_request9["outbound_no"], "OUT-P7-LOADED-2")
        self.assertEqual(todo_after_request9["loading_record_id"], loaded["loading"]["id"])
        self.assertEqual(todo_after_request9["loaded_quantity"], 2)
        self.assertIn(
            request9["entry"]["id"],
            [ref["id"] for ref in todo_after_request9.get("request_refs", [])],
        )

        trace_before_sync = material_flow.trace_ticket({
            "supplier": self.supplier,
            "delivery_no": "P7",
            "line_no": "1",
        })
        self.assertEqual(trace_before_sync["trace"]["used_batch_no"], "P7")
        self.assertEqual(trace_before_sync["trace"]["remaining_quantity"], 8)
        self.assertEqual(trace_before_sync["trace"]["original_inbound_no"], "MATE-P7-INIT")
        self.assertEqual(trace_before_sync["trace"]["supplement_credential_no"], "BCL-P7-WEIGH-10")
        self.assertEqual(trace_before_sync["trace"]["original_outbound_no"], "OUT-P7-LOADED-2")

        # 恢复交接：不改数量，只把签字装车同步到进场/对账投影。
        synced = material_flow.sync_handover(todo_id=todo_id)
        self.assertTrue(synced["ok"], synced.get("message"))
        self.assertEqual(synced["batch"]["available_quantity"], 8)
        self.assertEqual(synced["batch"]["sync_pending_loading_quantity"], 0)
        out_row = next(row for row in store.rows("material_out") if row["id"] == loaded["entry"]["id"])
        self.assertEqual(out_row["同步状态"], "synced")
        todo_row = next(row for row in store.rows("reconciliation_todos") if row["id"] == todo_id)
        self.assertEqual(todo_row["status"], "交接已同步")

        # 恢复后凭 P7 补录凭据继续退 8 袋；P8 完全不受影响。
        request8 = material_flow.create_outbound_request({
            "supplier": self.supplier,
            "delivery_no": "P7",
            "line_no": "1",
            "batch_no": "P7",
            "material_name": "袋装水泥",
            "quantity": 8,
            "confirm": True,
            "source_credential_id": supplement["entry"]["id"],
            "outbound_no": "OUT-P7-REMAIN-8",
            "operator": "库管",
        })
        self.assertTrue(request8["ok"], request8.get("message"))
        self.assertEqual(request8["entry"]["status"], "已确认")
        self.assertEqual(request8["batch"]["inbound_quantity"], 10)
        self.assertEqual(request8["batch"]["confirmed_out_quantity"], 10)
        self.assertEqual(request8["batch"]["available_quantity"], 0)

        trace_p7 = material_flow.trace_ticket({"supplier": self.supplier, "delivery_no": "P7"})
        self.assertEqual(trace_p7["trace"]["used_batch_no"], "P7")
        self.assertEqual(trace_p7["trace"]["remaining_quantity"], 0)
        self.assertEqual(trace_p7["trace"]["original_outbound_no"], "OUT-P7-LOADED-2")
        self.assertIn("OUT-P7-REMAIN-8", [r["registration_no"] for r in trace_p7["batch"]["outbound_records"]])

        trace_p8 = material_flow.trace_ticket({"supplier": self.supplier, "delivery_no": "P8"})
        self.assertTrue(trace_p8["ok"])
        self.assertEqual(trace_p8["trace"]["used_batch_no"], "P8")
        self.assertEqual(trace_p8["trace"]["inbound_quantity"], 6)
        self.assertEqual(trace_p8["trace"]["remaining_quantity"], 6)
        self.assertEqual(trace_p8["trace"]["original_inbound_no"], "MATE-P8-INIT")
        self.assertIsNone(trace_p8["trace"]["original_outbound_no"])

    def test_generic_outbound_action_validates_selected_batch(self) -> None:
        supplier = "通用动作批次隔离供应商"
        p7 = confirmed_in({
            "材料名称": "同一种袋装材料", "规格型号": "50kg", "进场数量": 8,
            "供应商": supplier, "登记编号": "GEN-ISOLATE-P7-IN",
            "批次号": "P7", "送货单号": "P7", "实际行号": "1",
        })
        confirmed_in({
            "材料名称": "同一种袋装材料", "规格型号": "50kg", "进场数量": 6,
            "供应商": supplier, "登记编号": "GEN-ISOLATE-P8-IN",
            "批次号": "P8", "送货单号": "P8", "实际行号": "1",
        })
        loaded = material_flow.register_loading({
            "supplier": supplier, "delivery_no": "P7", "batch_no": "P7",
            "quantity": 2, "source_credential_id": p7["id"],
            "outbound_no": "GEN-ISOLATE-P7--LOAD2", "signature": "签字",
        })
        self.assertTrue(loaded["ok"], loaded.get("message"))
        supplement = material_flow.supplement_delivery({
            "supplier": supplier, "delivery_no": "P7", "batch_no": "P7",
            "delivery_quantity": 8, "actual_quantity": 10,
            "credential_no": "GEN-ISOLATE-P7-SUP10",
        })
        self.assertTrue(supplement["ok"], supplement.get("message"))

        request9, missing = out_service.create_entry({
            "材料名称": "同一种袋装材料",
            "退场数量": 9,
            "退场原因": "通用接口申请",
            "登记编号": "GEN-ISOLATE-P7-REQ9",
            "供应商": supplier,
            "批次号": "P7",
            "送货单号": "P7",
            "实际行号": "1",
            "库存来源凭据ID": supplement["entry"]["id"],
        })
        self.assertIsNotNone(request9)
        self.assertEqual(missing, [])
        confirmed9, message9 = out_service.run_action(request9["id"], "确认退场")
        self.assertIsNone(confirmed9)
        self.assertIn("当前权威余量为 8 袋", message9)
        self.assertIn("GEN-ISOLATE-P7--LOAD2", message9)

        request8, missing = out_service.create_entry({
            "材料名称": "同一种袋装材料",
            "退场数量": 8,
            "退场原因": "恢复交接后剩余量退场",
            "登记编号": "GEN-ISOLATE-P7-OUT8",
            "供应商": supplier,
            "批次号": "P7",
            "送货单号": "P7",
            "实际行号": "1",
            "库存来源凭据ID": supplement["entry"]["id"],
        })
        self.assertIsNotNone(request8)
        confirmed8, message8 = out_service.run_action(request8["id"], "确认退场")
        self.assertIsNotNone(confirmed8, message8)
        self.assertEqual(confirmed8["status"], "已确认")

        trace_p7 = material_flow.trace_ticket({"supplier": supplier, "delivery_no": "P7"})
        trace_p8 = material_flow.trace_ticket({"supplier": supplier, "delivery_no": "P8"})
        self.assertEqual(trace_p7["trace"]["remaining_quantity"], 0)
        self.assertEqual(trace_p8["trace"]["remaining_quantity"], 6)

    def test_reverse_supplement_order_and_cross_supplier_same_number(self) -> None:
        reverse_supplier = "反向顺序供应商"
        p8 = confirmed_in({
            "材料名称": "袋装水泥", "规格型号": "50kg", "进场数量": 6,
            "供应商": reverse_supplier, "登记编号": "MATE-REV-P8",
            "批次号": "P8", "送货单号": "P8", "实际行号": "1",
        })
        p7 = confirmed_in({
            "材料名称": "袋装水泥", "规格型号": "50kg", "进场数量": 8,
            "供应商": reverse_supplier, "登记编号": "MATE-REV-P7",
            "批次号": "P7", "送货单号": "P7", "实际行号": "1",
        })

        # 故意先补 P8，再补 P7；台账顺序不得影响批次身份和余量。
        sup_p8 = material_flow.supplement_delivery({
            "supplier": reverse_supplier, "delivery_no": "P8", "line_no": "1",
            "batch_no": "P8", "material_name": "袋装水泥",
            "delivery_quantity": 6, "actual_quantity": 6,
            "credential_no": "BCL-REV-P8",
        })
        sup_p7 = material_flow.supplement_delivery({
            "supplier": reverse_supplier, "delivery_no": "P7", "line_no": "1",
            "batch_no": "P7", "material_name": "袋装水泥",
            "delivery_quantity": 8, "actual_quantity": 10,
            "weigh_ticket_no": "WB-REV-P7", "credential_no": "BCL-REV-P7",
        })
        self.assertEqual(sup_p8["batch"]["available_quantity"], 6)
        self.assertEqual(sup_p7["batch"]["available_quantity"], 10)

        loaded_p7 = material_flow.register_loading({
            "supplier": reverse_supplier, "delivery_no": "P7", "line_no": "1",
            "batch_no": "P7", "quantity": 2, "source_credential_id": p7["id"],
            "outbound_no": "OUT-REV-P7-2", "signature": "签字",
        })
        self.assertEqual(loaded_p7["batch"]["available_quantity"], 8)
        trace_p7 = material_flow.trace_ticket({
            "supplier": reverse_supplier, "delivery_no": "P7",
        })
        self.assertEqual(trace_p7["trace"]["remaining_quantity"], 8)
        self.assertEqual(trace_p7["trace"]["original_inbound_no"], "MATE-REV-P7")
        self.assertEqual(trace_p7["trace"]["supplement_credential_no"], "BCL-REV-P7")
        self.assertEqual(trace_p7["trace"]["original_outbound_no"], "OUT-REV-P7-2")
        trace_p8 = material_flow.trace_ticket({
            "supplier": reverse_supplier, "delivery_no": "P8",
        })
        self.assertEqual(trace_p8["trace"]["remaining_quantity"], 6)
        self.assertEqual(trace_p8["trace"]["original_inbound_no"], "MATE-REV-P8")

        # 跨供应商同号 P7 必须分别入账，不能互相占用或去重。
        other_supplier = "另一家同名单号供应商"
        other_p7 = material_flow.supplement_delivery({
            "supplier": other_supplier, "delivery_no": "P7", "line_no": "1",
            "batch_no": "P7", "material_name": "袋装水泥",
            "delivery_quantity": 20, "actual_quantity": 20,
            "credential_no": "BCL-OTHER-P7",
        })
        self.assertTrue(other_p7["ok"])
        self.assertNotEqual(other_p7["batch"]["batch_key"], sup_p7["batch"]["batch_key"])
        self.assertEqual(other_p7["batch"]["inbound_quantity"], 20)
        other_trace = material_flow.trace_ticket({
            "supplier": other_supplier, "delivery_no": "P7",
        })
        self.assertEqual(other_trace["trace"]["remaining_quantity"], 20)
        same_number_trace = material_flow.trace_ticket({"delivery_no": "P7"})
        # 不带供应商时匹配到多个批次，服务应要求补充身份而不是任选一个。
        self.assertIsNone(same_number_trace["batch"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
