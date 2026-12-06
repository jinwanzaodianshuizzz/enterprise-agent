/**
 * 会话标题派生的单元测试（ADR-0040 D6）。
 */

import { describe, expect, it } from 'vitest'

import type { MessageItem } from '../api/types'

import { DEFAULT_TITLE, deriveSessionTitle } from './session-title'

/** 造一条消息。 */
function 消息(role: string, content: string, seq = 1): MessageItem {
  return {
    messageId: `m-${seq}`,
    role,
    content,
    seq,
    createdAt: '2026-12-06T00:00:00+00:00',
  }
}

describe('会话标题派生', () => {
  it('取第一条用户消息', () => {
    const 标题 = deriveSessionTitle([
      消息('user', '查一下付款记录'),
      消息('assistant', '好的，我来查', 2),
    ])

    expect(标题).toBe('查一下付款记录')
  })

  it('跳过助手消息 —— 只看 user', () => {
    const 标题 = deriveSessionTitle([
      消息('assistant', '助手先开口了', 1),
      消息('user', '我的问题', 2),
    ])

    expect(标题).toBe('我的问题')
  })

  it('没有用户消息时用占位标题', () => {
    expect(deriveSessionTitle([消息('assistant', '你好', 1)])).toBe(DEFAULT_TITLE)
    expect(deriveSessionTitle([])).toBe(DEFAULT_TITLE)
  })

  it('用户消息是空白时用占位标题', () => {
    expect(deriveSessionTitle([消息('user', '   \n  ')])).toBe(DEFAULT_TITLE)
  })

  it('去掉换行 —— 多行消息压成一行', () => {
    const 标题 = deriveSessionTitle([消息('user', '第一行\n第二行\n  第三行')])

    expect(标题).toBe('第一行 第二行 第三行')
  })

  it('超过 40 字时截断并加省略号', () => {
    const 长文本 = '一'.repeat(50)
    const 标题 = deriveSessionTitle([消息('user', 长文本)])

    expect(标题).toBe(`${'一'.repeat(40)}…`)
    expect(标题.length).toBe(41)
  })

  it('正好 40 字时不加省略号', () => {
    const 标题 = deriveSessionTitle([消息('user', '一'.repeat(40))])

    expect(标题).toBe('一'.repeat(40))
  })
})
