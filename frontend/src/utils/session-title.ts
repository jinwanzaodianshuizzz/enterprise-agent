/**
 * 会话标题派生（ADR-0040 D6）。
 *
 * **规则** —— 取该会话**第一条 `role == "user"`** 的消息内容 →
 * 去掉换行 → 截断到 40 字符；没有用户消息 ⇒ 「新会话」。
 *
 * **为什么取首条而不是末条** —— 末条通常是**模型自己的回复**，
 * 用它当标题会出现「标题和助手说的话一样」的怪异列表。
 * 首条用户消息才是「用户问了什么」。
 *
 * **为什么前端派生** —— 后端 `runtime.agent_session.title` 在 Phase 1.2
 * 恒为 `NULL`（ADR-0039 未要求写它）；回填标题要改 Phase 1.2 已落地的
 * 行为，前端派生则**不动后端**。
 */

import type { MessageItem } from '../api/types'

/** 标题的最大长度。 */
export const TITLE_MAX_LENGTH = 40

/** 没有用户消息时的占位标题。 */
export const DEFAULT_TITLE = '新会话'

/**
 * 派生会话标题。
 *
 * @param messages 该会话的消息历史（按 `seq` 升序）。
 * @returns 派生的标题。
 */
export function deriveSessionTitle(messages: MessageItem[]): string {
  const 首条用户消息 = messages.find((消息) => 消息.role === 'user')
  if (首条用户消息 === undefined) {
    return DEFAULT_TITLE
  }

  const 文本 = 首条用户消息.content.replace(/\s+/g, ' ').trim()
  if (文本 === '') {
    return DEFAULT_TITLE
  }

  return 文本.length > TITLE_MAX_LENGTH
    ? `${文本.slice(0, TITLE_MAX_LENGTH)}…`
    : 文本
}
