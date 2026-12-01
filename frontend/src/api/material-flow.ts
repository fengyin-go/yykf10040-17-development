import { fetchJson, request } from './client'

export type FlowObject = Record<string, unknown>

async function postFlow<T = any>(path: string, body: FlowObject): Promise<T> {
  const response = await request(path, {
    method: 'POST',
    body: JSON.stringify(body),
  })
  const text = await response.text()
  const data = text ? (JSON.parse(text) as T) : ({} as T)
  if (!response.ok) {
    const message = (data as { message?: string })?.message ?? `接口返回 ${response.status}`
    throw new Error(message)
  }
  return data
}

function queryString(params: Record<string, string>): string {
  return new URLSearchParams(Object.entries(params).filter(([, value]) => value !== '')).toString()
}

export const materialFlowApi = {
  batches(): Promise<{ ok: boolean; items: any[]; total: number }> {
    return fetchJson('/api/material-flow/batches')
  },
  todos(status?: string): Promise<{ ok: boolean; items: any[]; total: number }> {
    return fetchJson(`/api/material-flow/todos${status ? `?status=${encodeURIComponent(status)}` : ''}`)
  },
  trace(params: Record<string, string>): Promise<any> {
    return fetchJson(`/api/material-flow/trace?${queryString(params)}`)
  },
  supplement(body: FlowObject): Promise<any> {
    return postFlow('/api/material-flow/delivery-supplement', body)
  },
  importDelivery(body: FlowObject): Promise<any> {
    return postFlow('/api/material-flow/delivery-import', body)
  },
  registerLoading(body: FlowObject): Promise<any> {
    return postFlow('/api/material-flow/loading', body)
  },
  createOutbound(body: FlowObject): Promise<any> {
    return postFlow('/api/material-flow/outbound-request', body)
  },
  syncTodo(todoId: number): Promise<any> {
    return postFlow(`/api/material-flow/todos/${todoId}/sync`, {})
  },
  syncOutbound(outboundId: number): Promise<any> {
    return postFlow(`/api/material-flow/handover/${outboundId}/sync`, {})
  },
}
