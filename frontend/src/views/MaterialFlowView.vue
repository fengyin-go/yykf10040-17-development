<template>
  <section class="page flow-page" data-testid="material-flow-page">
    <header class="page-head">
      <div>
        <h2>送货补录与交接对账</h2>
        <p class="page-desc">
          供应商送货单按“送货方 + 送货单 + 实际行号”补录到货批次；签字装车、进场补录和对账待办共同维护批次余量，P7 与 P8 分别入账。
        </p>
      </div>
      <div class="page-actions">
        <button class="btn" data-testid="flow-reload" type="button" :disabled="busy" @click="reloadAll">
          刷新台账
        </button>
        <RouterLink class="btn primary" to="/material_in">返回材料进场</RouterLink>
        <RouterLink class="btn" to="/material_out">返回余料退场</RouterLink>
      </div>
    </header>

    <div v-if="notice" class="flow-notice" :class="notice.type" role="status" data-testid="flow-notice">
      {{ notice.text }}
    </div>

    <div class="stat-row">
      <article class="stat-card">
        <span class="stat-label">跟踪批次</span>
        <strong class="stat-value">{{ batches.length }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">待交接/对账</span>
        <strong class="stat-value">{{ pendingTodos.length }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">待同步装车袋数</span>
        <strong class="stat-value">{{ pendingLoadingQty }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">P7 当前可退</span>
        <strong class="stat-value">{{ p7Batch?.available_quantity ?? '—' }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">P8 当前可退</span>
        <strong class="stat-value">{{ p8Batch?.available_quantity ?? '—' }}</strong>
      </article>
    </div>

    <div class="flow-grid">
      <section class="flow-card" data-testid="supplement-card">
        <h3>1. 送货单明细补录</h3>
        <p class="flow-help">司机过磅票核对实到 10 袋时，将“核对实到数量”填为 10；同一身份重传只去重，不新增进场量。</p>
        <div class="form-grid">
          <label><span>送货方</span><input v-model="supplementForm.supplier" data-testid="supplier-supplier" placeholder="例如：华建建材" /></label>
          <label><span>送货单号</span><input v-model="supplementForm.delivery_no" data-testid="supplier-delivery-no" /></label>
          <label><span>实际行号</span><input v-model="supplementForm.line_no" data-testid="supplier-line-no" /></label>
          <label><span>批次号</span><input v-model="supplementForm.batch_no" data-testid="supplier-batch-no" /></label>
          <label><span>材料名称</span><input v-model="supplementForm.material_name" data-testid="supplier-material" /></label>
          <label><span>规格型号</span><input v-model="supplementForm.spec" /></label>
          <label><span>送货单数量（袋）</span><input v-model.number="supplementForm.delivery_quantity" type="number" min="0" /></label>
          <label><span>核对实到数量（袋）</span><input v-model.number="supplementForm.actual_quantity" type="number" min="0" data-testid="supplier-actual-qty" /></label>
          <label><span>过磅票号</span><input v-model="supplementForm.weigh_ticket_no" /></label>
          <label><span>补录凭据编号（可空）</span><input v-model="supplementForm.credential_no" /></label>
          <label><span>材料员</span><input v-model="supplementForm.operator" /></label>
          <label class="span-2"><span>备注</span><input v-model="supplementForm.remark" /></label>
        </div>
        <div class="page-actions">
          <button class="btn primary" data-testid="submit-supplement" type="button" :disabled="busy" @click="submitSupplement(false)">
            {{ busy ? '提交中…' : '保存进场补录凭据' }}
          </button>
          <button class="btn" data-testid="resubmit-delivery" type="button" :disabled="busy" @click="submitSupplement(true)">
            重复导入同一送货单
          </button>
        </div>
      </section>

      <section class="flow-card" data-testid="loading-card">
        <h3>2. 另一终端签字装车</h3>
        <p class="flow-help">已真实装车的两袋只计一次；装车记录带单独签字和终端，默认进入“已签字待同步”对账待办。</p>
        <div class="form-grid">
          <label class="span-2"><span>选择批次（自动带身份）</span>
            <select v-model="loadingForm.batch_key" data-testid="loading-batch-select" @change="selectLoadingBatch">
              <option value="">手工填写或选择批次</option>
              <option v-for="batch in batches" :key="batch.batch_key" :value="batch.batch_key">
                {{ batch.batch_no }} / {{ batch.supplier || '未填供应商' }} / 可退 {{ batch.available_quantity }}
              </option>
            </select>
          </label>
          <label><span>送货方</span><input v-model="loadingForm.supplier" /></label>
          <label><span>送货单号</span><input v-model="loadingForm.delivery_no" /></label>
          <label><span>实际行号</span><input v-model="loadingForm.line_no" /></label>
          <label><span>批次号</span><input v-model="loadingForm.batch_no" /></label>
          <label><span>材料名称</span><input v-model="loadingForm.material_name" /></label>
          <label><span>装车数量（袋）</span><input v-model.number="loadingForm.quantity" type="number" min="1" data-testid="loading-qty" /></label>
          <label><span>原进场凭据ID（可空）</span><input v-model="loadingForm.source_credential_id" placeholder="选择批次后自动取原凭据" /></label>
          <label><span>退场办理号</span><input v-model="loadingForm.outbound_no" /></label>
          <label><span>装车终端</span><input v-model="loadingForm.terminal_id" /></label>
          <label><span>装车签字</span><input v-model="loadingForm.signature" /></label>
          <label><span>经办人</span><input v-model="loadingForm.operator" /></label>
          <label class="span-2"><span>退场原因</span><input v-model="loadingForm.reason" /></label>
        </div>
        <div class="page-actions">
          <button class="btn primary" data-testid="submit-loading" type="button" :disabled="busy" @click="submitLoading">
            登记签字装车
          </button>
        </div>
      </section>

      <section class="flow-card" data-testid="outbound-card">
        <h3>3. 库管按补录凭据申请/办理剩余量</h3>
        <p class="flow-help">交接未同步时申请 9 袋会被批次权威余量拒绝；恢复交接后 P7 可继续办理 8 袋，P8 始终独立。</p>
        <div class="form-grid">
          <label class="span-2"><span>选择库存批次</span>
            <select v-model="outboundForm.batch_key" data-testid="outbound-batch-select" @change="selectOutboundBatch">
              <option value="">请选择 P7 或 P8 批次</option>
              <option v-for="batch in batches" :key="batch.batch_key" :value="batch.batch_key">
                {{ batch.batch_no }} / {{ batch.supplier || '未填供应商' }} / 权威可退 {{ batch.available_quantity }}
              </option>
            </select>
          </label>
          <label><span>送货方</span><input v-model="outboundForm.supplier" /></label>
          <label><span>送货单号</span><input v-model="outboundForm.delivery_no" /></label>
          <label><span>实际行号</span><input v-model="outboundForm.line_no" /></label>
          <label><span>批次号</span><input v-model="outboundForm.batch_no" /></label>
          <label><span>材料名称</span><input v-model="outboundForm.material_name" /></label>
          <label><span>申请数量（袋）</span><input v-model.number="outboundForm.quantity" type="number" min="1" data-testid="outbound-qty" /></label>
          <label><span>补录凭据ID（可空）</span><input v-model="outboundForm.source_credential_id" /></label>
          <label><span>出库办理号</span><input v-model="outboundForm.outbound_no" /></label>
          <label><span>库管</span><input v-model="outboundForm.operator" /></label>
          <label><span>退场原因</span><input v-model="outboundForm.reason" /></label>
          <label class="check-field"><input v-model="outboundForm.confirm" type="checkbox" data-testid="outbound-confirm" /> <span>直接确认办理（否则只登记申请）</span></label>
        </div>
        <div class="page-actions">
          <button class="btn primary" data-testid="submit-outbound" type="button" :disabled="busy" @click="submitOutbound">
            提交出库申请
          </button>
        </div>
      </section>

      <section class="flow-card wide" data-testid="trace-card">
        <h3>4. 两张票反向补到时的批次追溯</h3>
        <div class="trace-form">
          <input v-model="traceQuery.supplier" placeholder="送货方（跨供应商同号时必填）" data-testid="trace-supplier" />
          <input v-model="traceQuery.delivery_no" placeholder="送货单号/批次，如 P7" data-testid="trace-delivery-no" />
          <input v-model="traceQuery.line_no" placeholder="实际行号" />
          <input v-model="traceQuery.batch_no" placeholder="批次号" />
          <button class="btn primary" data-testid="query-trace" type="button" :disabled="busy" @click="queryTrace">查询真正批次</button>
        </div>
        <div v-if="trace" class="trace-result" data-testid="trace-result">
          <p v-if="trace.ok === false" class="error-text">{{ trace.message }}</p>
          <template v-else-if="trace.trace">
            <div class="trace-grid">
              <div><span>真正使用批次</span><strong>{{ trace.trace.used_batch_no }}</strong></div>
              <div><span>核实进场</span><strong>{{ trace.trace.inbound_quantity }} 袋</strong></div>
              <div><span>已真实装车/退场</span><strong>{{ trace.trace.loaded_quantity }} 袋</strong></div>
              <div><span>当前余量</span><strong>{{ trace.trace.remaining_quantity }} 袋</strong></div>
              <div><span>原进场办理号</span><strong>{{ trace.trace.original_inbound_no || '—' }}</strong></div>
              <div><span>补录凭据号</span><strong>{{ trace.trace.supplement_credential_no || '—' }}</strong></div>
              <div><span>原装车/退场办理号</span><strong>{{ trace.trace.original_outbound_no || '—' }}</strong></div>
            </div>
            <details v-if="trace.batch?.outbound_records?.length">
              <summary>查看全部退场/装车记录</summary>
              <table class="data-table compact">
                <thead><tr><th>办理号</th><th>数量</th><th>状态</th><th>签字</th><th>同步</th><th>原因/说明</th></tr></thead>
                <tbody>
                  <tr v-for="record in trace.batch.outbound_records" :key="record.id">
                    <td>{{ record.registration_no }}</td><td>{{ record.quantity }}</td><td>{{ record.status }}</td>
                    <td>{{ record.signature || '—' }}</td><td>{{ record.sync_status || '—' }}</td>
                    <td>{{ record.reject_reason || record.reason || '—' }}</td>
                  </tr>
                </tbody>
              </table>
            </details>
          </template>
        </div>
      </section>
    </div>

    <section class="flow-card" data-testid="batches-card">
      <h3>批次库存台账（送货明细 + 装车记录推导）</h3>
      <div class="table-scroll">
        <table class="data-table">
          <thead>
            <tr>
              <th>批次</th><th>送货方</th><th>送货单/行号</th><th>材料</th>
              <th>核实进场</th><th>已确认装车/退场</th><th>待确认</th><th>已驳回</th>
              <th>权威余量</th><th>未同步装车</th><th>补录凭据</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="batch in batches" :key="batch.batch_key" :data-testid="`batch-row-${batch.batch_no}`">
              <td><strong>{{ batch.batch_no }}</strong></td>
              <td>{{ batch.supplier || '—' }}</td>
              <td>{{ batch.delivery_no }} / {{ batch.line_no }}</td>
              <td>{{ batch.material_name || '—' }}</td>
              <td>{{ batch.inbound_quantity }}</td>
              <td>{{ batch.confirmed_out_quantity }}</td>
              <td>{{ batch.pending_out_quantity }}</td>
              <td>{{ batch.rejected_out_quantity }}</td>
              <td><strong :class="{ 'danger-number': batch.available_quantity < 0 }">{{ batch.available_quantity }}</strong></td>
              <td>{{ batch.sync_pending_loading_quantity }}</td>
              <td>{{ latestSupplementNo(batch) || '—' }}</td>
            </tr>
            <tr v-if="!batches.length"><td colspan="11" class="empty-state">暂无批次，先补录供应商送货单。</td></tr>
          </tbody>
        </table>
      </div>
    </section>

    <section class="flow-card" data-testid="todos-card">
      <h3>对账待办（材料进场与余料退场共同提交）</h3>
      <div class="table-scroll">
        <table class="data-table">
          <thead>
            <tr><th>待办号</th><th>批次</th><th>状态</th><th>进场/补录</th><th>装车/退场办理号</th><th>数量核对</th><th>操作</th></tr>
          </thead>
          <tbody>
            <tr v-for="todo in todos" :key="todo.id" :data-testid="`todo-row-${todo.id}`">
              <td>{{ todo.todo_no }}</td>
              <td>{{ todo.batch_no }}<br /><small>{{ todo.supplier }}</small></td>
              <td><span class="todo-status" :class="todo.sync_status">{{ todo.status }}</span></td>
              <td>{{ todo.supplement_credential_no || todo.material_credential_id || '—' }}</td>
              <td>{{ todo.outbound_no || '—' }}<br /><small v-if="todo.loading_record_id">装车记录 #{{ todo.loading_record_id }}</small></td>
              <td>
                送货 {{ todo.delivery_quantity ?? '—' }} / 实到 {{ todo.verified_quantity ?? '—' }} /
                装车 {{ todo.loaded_quantity ?? 0 }} / 余量 {{ todo.available_quantity ?? '—' }}
              </td>
              <td class="row-actions">
                <button
                  v-if="todo.sync_status === 'pending'"
                  class="link"
                  :data-testid="`sync-todo-${todo.id}`"
                  type="button"
                  :disabled="busy"
                  @click="syncTodo(todo.id)"
                >恢复交接同步</button>
                <span v-else class="muted-text">已同步</span>
              </td>
            </tr>
            <tr v-if="!todos.length"><td colspan="7" class="empty-state">暂无对账待办。</td></tr>
          </tbody>
        </table>
      </div>
    </section>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { materialFlowApi } from '@/api/material-flow'

const busy = ref(false)
const notice = ref<{ type: 'ok' | 'error'; text: string } | null>(null)
const batches = ref<any[]>([])
const todos = ref<any[]>([])
const trace = ref<any>(null)

const traceQuery = reactive({ supplier: '', delivery_no: 'P7', line_no: '', batch_no: '' })

const supplementForm = reactive({
  supplier: '',
  delivery_no: 'P7',
  line_no: '1',
  batch_no: 'P7',
  material_name: '袋装水泥',
  spec: '50kg/袋',
  delivery_quantity: 8 as number | string,
  actual_quantity: 10 as number | string,
  weigh_ticket_no: '',
  credential_no: '',
  operator: '材料员',
  remark: '',
})

const loadingForm = reactive({
  batch_key: '',
  supplier: '',
  delivery_no: 'P7',
  line_no: '1',
  batch_no: 'P7',
  material_name: '袋装水泥',
  quantity: 2 as number | string,
  source_credential_id: '' as number | string,
  outbound_no: '',
  terminal_id: 'terminal-B',
  signature: '单独装车签字',
  operator: '另一终端库管',
  reason: '余料退场装车',
})

const outboundForm = reactive({
  batch_key: '',
  supplier: '',
  delivery_no: 'P7',
  line_no: '1',
  batch_no: 'P7',
  material_name: '袋装水泥',
  quantity: 9 as number | string,
  source_credential_id: '' as number | string,
  outbound_no: '',
  operator: '库管',
  reason: '余料退场',
  confirm: false,
})

const pendingTodos = computed(() => todos.value.filter((todo) => todo.sync_status === 'pending' || todo.status === '待交接同步'))
const pendingLoadingQty = computed(() => batches.value.reduce((sum, batch) => sum + Number(batch.sync_pending_loading_quantity || 0), 0))
const p7Batch = computed(() => batches.value.find((batch) => String(batch.batch_no).toUpperCase() === 'P7'))
const p8Batch = computed(() => batches.value.find((batch) => String(batch.batch_no).toUpperCase() === 'P8'))

function toNumber(value: unknown, fallback = 0): number {
  if (typeof value === 'number' && Number.isFinite(value)) return value
  const matched = String(value ?? '').replace(/,/g, '').match(/-?\d+(?:\.\d+)?/)
  return matched ? Number(matched[0]) : fallback
}

function showResult(result: any, fallback: string): void {
  if (result && result.ok === false) {
    notice.value = { type: 'error', text: result.message || '操作未通过业务校验' }
  } else {
    notice.value = { type: 'ok', text: result?.message || fallback }
  }
}

async function reloadAll(): Promise<void> {
  const [batchResult, todoResult] = await Promise.all([
    materialFlowApi.batches(),
    materialFlowApi.todos(),
  ])
  batches.value = batchResult.items || []
  todos.value = todoResult.items || []
}

async function withBusy(action: () => Promise<any>, fallback: string): Promise<void> {
  busy.value = true
  notice.value = null
  try {
    const result = await action()
    showResult(result, fallback)
    await reloadAll()
  } catch (error) {
    notice.value = { type: 'error', text: error instanceof Error ? error.message : '请求失败' }
  } finally {
    busy.value = false
  }
}

function fillIdentity(target: typeof loadingForm | typeof outboundForm, batch: any): void {
  target.supplier = batch.supplier || ''
  target.delivery_no = batch.delivery_no || ''
  target.line_no = String(batch.line_no || '1')
  target.batch_no = batch.batch_no || ''
  target.material_name = batch.material_name || ''
}

function selectLoadingBatch(): void {
  const batch = batches.value.find((item) => item.batch_key === loadingForm.batch_key)
  if (!batch) return
  fillIdentity(loadingForm, batch)
  const original = batch.credentials?.find((item: any) => item.ledger_role !== 'correction') || batch.credentials?.[0]
  loadingForm.source_credential_id = original?.id ?? ''
}

function selectOutboundBatch(): void {
  const batch = batches.value.find((item) => item.batch_key === outboundForm.batch_key)
  if (!batch) return
  fillIdentity(outboundForm, batch)
  const supplement = [...(batch.credentials || [])].reverse().find((item: any) => item.credential_type === '送货单补录')
  const latest = supplement || [...(batch.credentials || [])].reverse()[0]
  outboundForm.source_credential_id = latest?.id ?? ''
}

function latestSupplementNo(batch: any): string {
  const supplements = (batch.credentials || []).filter((item: any) => item.credential_type === '送货单补录')
  return supplements.length ? supplements[supplements.length - 1].registration_no || '—' : ''
}

async function submitSupplement(duplicate: boolean): Promise<void> {
  const body = {
    ...supplementForm,
    delivery_quantity: toNumber(supplementForm.delivery_quantity),
    actual_quantity: toNumber(supplementForm.actual_quantity),
  }
  await withBusy(
    () => duplicate ? materialFlowApi.importDelivery(body) : materialFlowApi.supplement(body),
    duplicate ? '重复导入已处理' : '进场补录凭据已保存',
  )
}

async function submitLoading(): Promise<void> {
  const body: Record<string, unknown> = {
    ...loadingForm,
    quantity: toNumber(loadingForm.quantity),
    source_credential_id: loadingForm.source_credential_id === '' ? undefined : toNumber(loadingForm.source_credential_id),
  }
  await withBusy(() => materialFlowApi.registerLoading(body), '签字装车已登记')
}

async function submitOutbound(): Promise<void> {
  const body: Record<string, unknown> = {
    ...outboundForm,
    quantity: toNumber(outboundForm.quantity),
    source_credential_id: outboundForm.source_credential_id === '' ? undefined : toNumber(outboundForm.source_credential_id),
  }
  await withBusy(() => materialFlowApi.createOutbound(body), '出库申请已提交')
}

async function queryTrace(): Promise<void> {
  busy.value = true
  notice.value = null
  try {
    trace.value = await materialFlowApi.trace({ ...traceQuery })
    if (trace.value?.ok === false) notice.value = { type: 'error', text: trace.value.message }
  } catch (error) {
    notice.value = { type: 'error', text: error instanceof Error ? error.message : '追溯查询失败' }
  } finally {
    busy.value = false
  }
}

async function syncTodo(id: number): Promise<void> {
  await withBusy(() => materialFlowApi.syncTodo(id), '交接已恢复同步')
}

onMounted(reloadAll)
</script>

<style scoped>
.flow-page { --flow-brand: #175849; }
.flow-notice { margin: 12px 0; padding: 10px 14px; border-radius: 8px; font-size: 13px; line-height: 1.6; white-space: pre-wrap; }
.flow-notice.ok { background: #e8f3ec; border: 1px solid #9cc7ad; color: #174634; }
.flow-notice.error { background: #fdeceb; border: 1px solid #f0a9a2; color: #9b1c12; }
.flow-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(360px, 1fr)); gap: 14px; margin: 14px 0; }
.flow-card { background: #fff; border: 1px solid var(--border); border-radius: 12px; padding: 16px; margin-bottom: 14px; }
.flow-grid .flow-card { margin-bottom: 0; }
.flow-card.wide { grid-column: 1 / -1; }
.flow-card h3 { margin: 0 0 6px; font-size: 17px; color: #193e32; }
.flow-help { margin: 0 0 12px; color: var(--muted); font-size: 12px; line-height: 1.7; }
.form-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
.form-grid label { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: var(--muted); }
.form-grid input, .form-grid select { width: 100%; border: 1px solid #9eafa4; border-radius: 6px; padding: 8px; font: inherit; color: #192e27; background: #fff; }
.form-grid .span-2 { grid-column: 1 / -1; }
.check-field { flex-direction: row !important; align-items: center; gap: 8px !important; color: #192e27 !important; font-size: 13px !important; }
.check-field input { width: auto !important; }
.trace-form { display: flex; flex-wrap: wrap; gap: 8px; margin: 10px 0; }
.trace-form input { min-width: 180px; flex: 1; border: 1px solid #9eafa4; border-radius: 6px; padding: 8px; font: inherit; }
.trace-result { border-top: 1px solid var(--border); padding-top: 12px; }
.trace-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 10px; }
.trace-grid div { background: #f4f7f4; border-radius: 8px; padding: 10px; display: flex; flex-direction: column; gap: 4px; }
.trace-grid span { font-size: 12px; color: var(--muted); }
.trace-grid strong { font-size: 15px; word-break: break-all; }
.compact { margin-top: 12px; }
.danger-number { color: #b42318; }
.todo-status { padding: 3px 8px; border-radius: 999px; font-size: 12px; background: #eef2ef; }
.todo-status.pending { background: #fff1d6; color: #9a5b00; }
.todo-status.synced { background: #e3f2e8; color: #17603a; }
.muted-text { color: var(--muted); font-size: 12px; }
small { color: var(--muted); }
@media (max-width: 720px) {
  .form-grid { grid-template-columns: 1fr; }
}
</style>
