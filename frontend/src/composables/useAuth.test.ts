/**
 * 认证态的单元测试 —— 存取、过期判定、登出（ADR-0040 D5）。
 */

import { beforeEach, describe, expect, it } from 'vitest'

import { currentToken, currentUser, isAuthenticated, logout, restore } from './useAuth'

const 存储键 = 'ea.auth.session'

/** 造一份落盘数据。 */
function 存(覆盖: Record<string, unknown> = {}): void {
  window.sessionStorage.setItem(
    存储键,
    JSON.stringify({
      accessToken: 'token-1',
      expiresIn: 3600,
      savedAt: Date.now(),
      userId: 'user-1',
      tenantId: 'tenant-1',
      displayName: '爱丽丝',
      roles: ['agent_user'],
      ...覆盖,
    }),
  )
}

beforeEach(() => {
  window.sessionStorage.clear()
  logout()
})

describe('认证态恢复', () => {
  it('存储为空时未认证', () => {
    expect(restore()).toBe(false)
    expect(isAuthenticated()).toBe(false)
    expect(currentToken()).toBe('')
    expect(currentUser()).toBeNull()
  })

  it('存储有效时恢复出令牌与用户', () => {
    存()

    expect(restore()).toBe(true)
    expect(isAuthenticated()).toBe(true)
    expect(currentToken()).toBe('token-1')
    expect(currentUser()?.displayName).toBe('爱丽丝')
  })

  it('令牌已过期时视为未认证并清掉存储', () => {
    存({ savedAt: Date.now() - 7200 * 1000, expiresIn: 3600 })

    expect(restore()).toBe(false)
    expect(isAuthenticated()).toBe(false)
    expect(window.sessionStorage.getItem(存储键)).toBeNull()
  })

  it('载荷不是合法 JSON 时视为未认证', () => {
    window.sessionStorage.setItem(存储键, '这不是 JSON')

    expect(restore()).toBe(false)
    expect(isAuthenticated()).toBe(false)
  })

  it('载荷缺字段时视为未认证', () => {
    window.sessionStorage.setItem(存储键, JSON.stringify({ accessToken: 'token-1' }))

    expect(restore()).toBe(false)
  })
})

describe('登出', () => {
  it('清掉存储与状态', () => {
    存()
    restore()

    logout()

    expect(window.sessionStorage.getItem(存储键)).toBeNull()
    expect(isAuthenticated()).toBe(false)
    expect(currentToken()).toBe('')
  })
})
