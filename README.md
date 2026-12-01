# 施工作业日志台

施工员、监理和项目经理协同填报每日作业日志、核对工序验收、追踪材料进场与设备调度。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/views/MaterialFlowView.vue  送货补录与交接对账工作台
│   ├── src/data/modules.ts              20个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/routers/material_flow.py  送货补录、批次台账、装车交接和对账待办接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/material_flow.py  P7/P8 批次身份、幂等补录和交接对账
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          SQLite JSON 记录仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 作业日志 | `daily_log` | 日志 | 施工日期、施工部位、作业内容 |
| 材料进场 | `material_in` | 材料进场 | 材料名称、规格型号、进场数量 |
| 设备调度 | `equipment` | 设备 | 设备名称、设备型号、调度时间 |
| 工序验收 | `inspection` | 工序验收 | 工序名称、验收日期、验收结果 |
| 安全检查 | `safety` | 安全检查 | 检查日期、检查部位、隐患描述 |
| 班组登记 | `worker` | 班组 | 班组名称、值班日期、出勤人数 |
| 砼浇筑记录 | `concrete` | 砼浇筑 | 浇筑部位、浇筑方量、配合比编号 |
| 钢筋验收 | `rebar` | 钢筋验收 | 验收部位、规格等级、绑扎间距 |
| 模板拆除 | `formwork` | 模板拆除 | 拆除部位、浇筑日期、养护天数 |
| 检测报告 | `test_report` | 检测报告 | 报告编号、检测项目、检测结果 |
| 变更签证 | `change_order` | 变更签证 | 变更内容、变更原因、工程量增减 |
| 气象观测 | `weather_log` | 气象观测 | 观测时间、温度读数、风速等级 |
| 余料退场 | `material_out` | 余料退场 | 材料名称、退场数量、退场原因 |
| 节点计划 | `milestone` | 节点计划 | 节点名称、计划日期、实际日期 |
| 现场影像 | `photo_log` | 现场影像 | 拍摄日期、拍摄部位、影像描述 |
| 分包管理 | `subcontractor` | 分包管理 | 分包单位、承包范围、进场日期 |
| 工器具领用 | `tooling` | 工器具 | 工具名称、规格型号、领用数量 |
| 止水节点 | `water_stop` | 止水节点 | 节点部位、止水材料、施工日期 |
| 整改记录 | `rectify` | 整改记录 | 整改事项、责任班组、整改期限 |
| 竣工移交 | `completion` | 竣工移交 | 移交项目、移交日期、接收单位 |

## 材料送货补录与 P7/P8 交接闭环

材料进场在原手工登记之外，新增“送货单补录”流程。前端入口为侧边栏“送货补录对账”（路由 `/material-flow`），后端领域逻辑集中在 `app/services/material_flow.py`，专用接口由 `app/routers/material_flow.py` 注册，且路由优先于通用 `/{module}/{entry_id}` 通配路由。

批次身份不是只看页面上的 P7/P8，而是使用 `供应商 + 送货单号 + 实际行号` 生成稳定 `batch_key`；跨供应商同号分别建账，相同身份重复导入只增加重传次数，不新增进场量，也不会删除已签字但尚未补传的装车结果。

核心接口：

| 方法与路径 | 作用 |
| --- | --- |
| `POST /api/material-flow/delivery-supplement` | 按送货单明细和过磅实到数保存进场补录凭据；也接受 `lines` 批量明细 |
| `POST /api/material-flow/delivery-import` | 送货单导入别名，重复身份幂等去重 |
| `POST /api/material-flow/loading` | 登记另一终端已单独签字的装车记录，生成 `loading_records` 和对账待办 |
| `POST /api/material-flow/outbound-request` | 按批次申请或直接确认出库；超余量时保存 `已驳回` 申请并返回可读原因 |
| `POST /api/material-flow/todos/{todo_id}/sync` | 恢复装车交接同步；只更新同步状态，不改数量 |
| `POST /api/material-flow/handover/{outbound_id}/sync` | 按原退场办理号恢复交接 |
| `GET /api/material-flow/batches` | 返回每个批次的核实进场、已确认装车/退场、待确认、驳回和权威余量 |
| `GET /api/material-flow/trace?supplier=...&delivery_no=P7` | 反查真正使用的批次、余量、原进场号、补录票号和原装车办理号 |
| `GET /api/material-flow/todos` | 查询对账待办 |
| `GET /api/reconciliation_todos` | 复用统一资源列表读取同一批对账待办 |
| `GET /api/material-flow/delivery-lines` | 查询去重后的送货明细 |

P7/P8 验收口径已由 `backend/tests/test_material_handover.py` 固化：

1. P7 先手工登 8 袋，P8 登 6 袋并确认。
2. 另一终端持原 P7 凭据签字装车 2 袋，办理号如 `OUT-P7-LOADED-2`，交接状态为未同步。
3. P7 过磅核对实到 10 袋，材料员按原单补录：补录票保存 `进场数量=10` 和修正增量 `ledger_delta=2`，P7 台账累计为 10；P8 仍为 6。
4. 相同送货方、送货单、实际行号重传不新增进场量，并保留上述签字装车记录。
5. 交接未同步时申请 P7 出库 9 袋，系统按 `10 - 2 = 8` 的权威余量拒绝，返回中包含补录票、原装车办理号、签字/同步状态、超量 1 袋以及“不能改用 P8”的说明。
6. 恢复交接同步不改变数量；随后凭 P7 补录凭据办理 8 袋成功，P7 核销完毕，P8 余量仍为 6。
7. 先补 P8 再补 P7，或两个供应商使用相同 P7 号，均按稳定批次身份分别查询和核销。

运行领域验收测试：

```bash
cd backend
.venv/bin/python -m unittest tests.test_material_handover -v
```

通用 `/api/material_out` 的“确认退场”动作也已改为批次级校验：带 `batch_key` 或 `库存来源凭据ID` 的记录只校验所选批次，不会把同材料名称的 P8 余量并入 P7。

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。
