/**
 * Task 接口 —— 异步执行的任务创建、取消与事件订阅（Phase 2.0c · 切片 C）。
 *
 * **为什么单独一个模块而不是并进 `api/sessions.ts`** ——
 * `sessions.ts` 的职责是**会话与消息**（Phase 1.2 的四个端点）；
 * Task 是**另一个资源**：它有自己的生命周期（`QUEUED → RUNNING → 终态`）、
 * 自己的事件流端点与取消语义，与「会话 / 消息」不是同一族对象。
 * 混在一个文件里会让 `sessions.ts` 同时承担两族资源的契约。
 *
 * **创建端点返回 202** —— 请求已被**接受并持久化**，但**尚未执行**；
 * 执行在 Worker 侧，前端通过事件流感知进展（ADR-0042 D2）。
 */

import { apiUrl, request } from './client'
import { openEventStream } from './sse'
import type { SSEFrame, SSEHandle } from './sse'
import type { TaskAccepted, TaskEvent } from './types'

/**
 * 创建一个任务。
 *
 * **请求体只有 `query`** —— 身份字段一律不带
 * （服务端从令牌解析，CLAUDE.md §4 红线 6）。
 *
 * @param token 访问令牌。
 * @param sessionId 会话标识。
 * @param query 用户输入。
 * @returns 受理结果（`task_id` 用于订阅事件流）。
 */
export async function createTask(
  token: string,
  sessionId: string,
  query: string,
): Promise<TaskAccepted> {
  const 载荷 = await request<{
    request_id: string
    task_id: string
    session_id: string
    status: string
  }>(`/sessions/${sessionId}/tasks`, {
    method: 'POST',
    token,
    body: { query },
  })

  return {
    requestId: 载荷.request_id,
    taskId: 载荷.task_id,
    sessionId: 载荷.session_id,
    status: 载荷.status,
  }
}

/**
 * 取消一个任务。
 *
 * **无请求体** —— 取消是对既有任务的**动作**，不需要参数。
 *
 * **幂等** —— 已取消再取消返回 **202 + 当前状态**，不报错（规格 §12.1）。
 *
 * @param token 访问令牌。
 * @param sessionId 会话标识。
 * @param taskId 任务标识。
 * @returns 受理结果。
 */
export async function cancelTask(
  token: string,
  sessionId: string,
  taskId: string,
): Promise<TaskAccepted> {
  const 载荷 = await request<{
    request_id: string
    task_id: string
    session_id: string
    status: string
  }>(`/sessions/${sessionId}/tasks/${taskId}/cancel`, {
    method: 'POST',
    token,
  })

  return {
    requestId: 载荷.request_id,
    taskId: 载荷.task_id,
    sessionId: 载荷.session_id,
    status: 载荷.status,
  }
}

/**
 * 订阅任务的事件流。
 *
 * **鉴权走 `Authorization` 头** —— 令牌在 `sessionStorage`，
 * `?token=` 会让它进 URL → 进 access log（ADR-0042 D14）。
 *
 * @param token 访问令牌。
 * @param sessionId 会话标识。
 * @param taskId 任务标识。
 * @param onEvent 事件回调（已解析为领域对象）。
 * @param onError 连接错误回调。
 * @param onOpen 连接建立成功回调。
 * @param signal 外部中断信号（组件卸载、取消按钮）。
 * @returns 订阅句柄（`close()` 断开并停止重连）。
 */
export function subscribeTaskEvents(
  token: string,
  sessionId: string,
  taskId: string,
  onEvent: (事件: TaskEvent) => void,
  onError?: (错误: unknown) => void,
  onOpen?: () => void,
  signal?: AbortSignal,
): SSEHandle {
  return openEventStream({
    url: apiUrl(`/sessions/${sessionId}/tasks/${taskId}/events`),
    token,
    signal,
    onOpen,
    onEvent: (帧: SSEFrame) => {
      const 事件 = 解析事件(帧)
      if (事件 !== null) {
        onEvent(事件)
      }
    },
    onError,
  })
}

/**
 * 把一个 SSE 帧解析成领域事件。
 *
 * **为什么解析失败就丢弃而不是抛错** —— 一帧坏数据不该让整条事件流断掉；
 * 丢一帧最坏是少一次状态刷新，下一帧仍会到达。
 *
 * @param 帧 SSE 帧。
 * @returns 领域事件；解析失败返回 `null`。
 */
function 解析事件(帧: SSEFrame): TaskEvent | null {
  let 载荷: unknown
  try {
    载荷 = JSON.parse(帧.data)
  } catch {
    return null
  }

  if (typeof 载荷 !== 'object' || 载荷 === null) {
    return null
  }

  const 原始 = 载荷 as Record<string, unknown>
  const 事件类型 =
    typeof 原始['event_type'] === 'string' && 原始['event_type'] !== ''
      ? (原始['event_type'] as string)
      : 帧.event

  const 内容载荷 = 原始['payload']

  return {
    taskId: typeof 原始['task_id'] === 'string' ? 原始['task_id'] : '',
    runId: typeof 原始['run_id'] === 'string' ? 原始['run_id'] : '',
    seq: typeof 原始['seq'] === 'number' ? 原始['seq'] : 0,
    eventType: 事件类型,
    payload:
      typeof 内容载荷 === 'object' && 内容载荷 !== null
        ? (内容载荷 as Record<string, unknown>)
        : {},
    createdAt: typeof 原始['created_at'] === 'string' ? 原始['created_at'] : '',
  }
}
