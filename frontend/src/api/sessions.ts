/**
 * 会话与消息接口 —— Phase 1.2 落地的四个端点。
 *
 * **形状窄化** —— 后端返回 snake_case，这里**在边界处转成 camelCase**，
 * 页面与组件只面对一套 camelCase 命名。
 */

import { request } from './client'
import type {
  CreatedSession,
  MessageItem,
  MessageList,
  SendMessageResult,
  SessionList,
  SessionSummary,
} from './types'

/**
 * 列出当前身份可见的会话。
 *
 * @param token 访问令牌。
 * @param limit 返回条数上限。
 * @param offset 跳过的条数。
 * @returns 会话列表（按最近活跃倒序）。
 */
export async function listSessions(
  token: string,
  limit = 50,
  offset = 0,
): Promise<SessionList> {
  const 载荷 = await request<{
    items: {
      session_id: string
      thread_id: string
      title: string | null
      created_at: string
      updated_at: string
    }[]
    total: number
  }>(`/sessions?limit=${limit}&offset=${offset}`, { token })

  const 项目: SessionSummary[] = (载荷.items ?? []).map((项) => ({
    sessionId: 项.session_id,
    threadId: 项.thread_id,
    title: 项.title,
    createdAt: 项.created_at,
    updatedAt: 项.updated_at,
  }))

  return { items: 项目, total: 载荷.total ?? 项目.length }
}

/**
 * 建立会话。
 *
 * @param token 访问令牌。
 * @returns 新建会话的标识。
 */
export async function createSession(token: string): Promise<CreatedSession> {
  const 载荷 = await request<{
    session_id: string
    thread_id: string
    created_at: string
  }>('/sessions', { method: 'POST', token })

  return {
    sessionId: 载荷.session_id,
    threadId: 载荷.thread_id,
    createdAt: 载荷.created_at,
  }
}

/**
 * 取会话的消息历史。
 *
 * @param token 访问令牌。
 * @param sessionId 会话标识。
 * @returns 消息列表（按 `seq` 升序）。
 */
export async function listMessages(token: string, sessionId: string): Promise<MessageList> {
  const 载荷 = await request<{
    items: {
      message_id: string
      role: string
      content: string
      seq: number
      created_at: string
    }[]
    total: number
  }>(`/sessions/${sessionId}/messages`, { token })

  const 项目: MessageItem[] = (载荷.items ?? []).map((项) => ({
    messageId: 项.message_id,
    role: 项.role,
    content: 项.content,
    seq: 项.seq,
    createdAt: 项.created_at,
  }))

  return { items: 项目, total: 载荷.total ?? 项目.length }
}

/**
 * 发送一条消息 —— 落库 + 同步执行。
 *
 * **耗时取决于模型调用** —— 后端有执行超时兜底，前端不另设超时。
 *
 * @param token 访问令牌。
 * @param sessionId 会话标识。
 * @param content 用户输入。
 * @returns 执行结果。
 */
export async function sendMessage(
  token: string,
  sessionId: string,
  content: string,
): Promise<SendMessageResult> {
  const 载荷 = await request<{
    request_id: string
    session_id: string
    message_id: string
    answer: string
    model: string
    usage?: Record<string, number>
  }>(`/sessions/${sessionId}/messages`, {
    method: 'POST',
    token,
    body: { content },
  })

  return {
    requestId: 载荷.request_id,
    sessionId: 载荷.session_id,
    messageId: 载荷.message_id,
    answer: 载荷.answer,
    model: 载荷.model,
    usage: 载荷.usage,
  }
}
