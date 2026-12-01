"""Durable module records; a write transaction holds its snapshot through validation."""

from contextlib import closing, contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import sqlite3

from app.seed import SEED_ROWS


class Store:
    def __init__(self):
        self.path = Path(os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.active = ContextVar("workbench_transaction", default=None)
        with closing(self.connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)"
            )
            db.executemany(
                "INSERT OR IGNORE INTO modules VALUES (?,?)",
                [
                    (name, json.dumps(rows, ensure_ascii=False))
                    for name, rows in SEED_ROWS.items()
                ],
            )

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    @contextmanager
    def edit(self, module):
        """单模块写事务；保持原有服务骨架使用方式。"""
        with self.edit_modules(module) as records:
            yield records[module]

    @contextmanager
    def edit_modules(self, *modules: str):
        """跨模块写事务：同一 SQLite 事务内载入并保存多个 JSON 记录集合。"""
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            records = {name: self.read(db, name) for name in modules}
            token = self.active.set((db, records))
            try:
                yield records
                for name, module_rows in records.items():
                    db.execute(
                        "INSERT INTO modules (name, records) VALUES (?, ?) "
                        "ON CONFLICT(name) DO UPDATE SET records=excluded.records",
                        (name, json.dumps(module_rows, ensure_ascii=False)),
                    )
            finally:
                self.active.reset(token)

    @staticmethod
    def read(db, module):
        row = db.execute(
            "SELECT records FROM modules WHERE name=?", (module,)
        ).fetchone()
        return json.loads(row[0]) if row else []

    def module_names(self):
        return sorted(SEED_ROWS)

    def rows(self, module):
        active = self.active.get()
        if active is not None:
            db, state = active
            if isinstance(state, dict):
                if module in state:
                    return state[module]
            else:  # 兼容早期单模块事务状态。
                current, records = state[1], state[2]
                if module == current:
                    return records
            return self.read(db, module)
        with closing(self.connect()) as db:
            return self.read(db, module)

    def find(self, module, entry_id):
        return next((row for row in self.rows(module) if row["id"] == entry_id), None)

    def overview(self):
        with closing(self.connect()) as db:
            stats_by_name: dict[str, dict[str, object]] = {}
            for key, encoded in db.execute(
                "SELECT name, records FROM modules ORDER BY name"
            ):
                rows = json.loads(encoded)
                stats_by_name[key] = dict(
                    name=key,
                    created=len(rows),
                    pending=sum(bool(r.get("pending")) for r in rows),
                    abnormal=sum(bool(r.get("abnormal")) for r in rows),
                )
            # 20 个通用业务模块保持原有概览口径；对账待办是本次新增的协同对象。
            modules = [stats_by_name[name] for name in SEED_ROWS if name in stats_by_name]
            if "reconciliation_todos" in stats_by_name:
                todo_stats = dict(stats_by_name["reconciliation_todos"])
                todo_stats["label"] = "对账待办"
                modules.append(todo_stats)
        cards = [{"label": "业务模块", "value": len(modules)}]
        for field, label in [
            ("created", "记录总数"),
            ("pending", "待处理"),
            ("abnormal", "异常量"),
        ]:
            cards.append({"label": label, "value": sum(row[field] for row in modules)})
        return {"cards": cards, "modules": modules}


store = Store()
