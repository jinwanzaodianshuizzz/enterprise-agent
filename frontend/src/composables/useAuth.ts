/**
 * 认证态 —— 令牌的存取、过期判定、登录与登出（ADR-0040 D4 / D5）。
 *
 * **模块级状态** —— 整个应用共享一份；这正是 `pinia` 在本项目要提供的
 * 核心能力，而此刻**只此一块**状态值得全局化（聊天页的会话列表与消息
 * 属于页面自身，放进全局反而制造难查的全局可变状态）。
 *
 * **存 `sessionStorage` 而非 `localStorage`** —— 令牌**跨会话长期驻留**
 * 会被同机其它脚本读到；`sessionStorage` 刷新保留、关闭标签页即失效。
 *
 * **过期判定只信自己存下的签发时刻与有效期** —— 不看别的。
 */

import { computed, ref } from 'vue'

import { login as 调登录 } from '../api/auth'
import { ApiError } from '../api/client'

/** `sessionStorage` 的键。 */
const STORAGE_KEY = 'ea.auth.session'

/** 落盘的认证信息。 */
interface StoredAuth {
  accessToken: string
  expiresIn: number
  savedAt: number
  userId: string
  tenantId: string
  displayName: string
  roles: string[]
}

/** 当前令牌 —— 空串表示未认证。 */
const 令牌 = ref<string>('')

/** 当前用户摘要。 */
const 用户 = ref<{
  userId: string
  tenantId: string
  displayName: string
  roles: string[]
} | null>(null)

/** 是否已认证 —— 令牌存在**且**未过期。 */
const 已认证 = computed(() => 令牌.value !== '')

/**
 * 从 `sessionStorage` 恢复认证态。
 *
 * **必须在首次路由导航前调用** —— 否则守卫会把「刷新后本已登录」
 * 误判为「未登录」而弹回登录页。
 *
 * @returns 恢复后是否处于已认证态。
 */
export function restore(): boolean {
  const 原始 = 读取存储()
  if (原始 === null) {
    清除状态()
    return false
  }

  if (已过期(原始)) {
    清除状态()
    return false
  }

  令牌.value = 原始.accessToken
  用户.value = {
    userId: 原始.userId,
    tenantId: 原始.tenantId,
    displayName: 原始.displayName,
    roles: 原始.roles ?? [],
  }
  return true
}

/**
 * 登录 —— 换取令牌并落盘。
 *
 * @param tenantCode 租户编码。
 * @param username 登录名。
 * @param password 口令。
 * @throws ApiError 凭据错误等后端错误。
 */
export async function login(
  tenantCode: string,
  username: string,
  password: string,
): Promise<void> {
  const 结果 = await 调登录(tenantCode, username, password)

  const 存储: StoredAuth = {
    accessToken: 结果.accessToken,
    expiresIn: 结果.expiresIn,
    savedAt: Date.now(),
    userId: 结果.userId,
    tenantId: 结果.tenantId,
    displayName: 结果.displayName,
    roles: 结果.roles,
  }

  写入存储(存储)
  令牌.value = 存储.accessToken
  用户.value = {
    userId: 存储.userId,
    tenantId: 存储.tenantId,
    displayName: 存储.displayName,
    roles: 存储.roles,
  }
}

/** 登出 —— 清存储与状态。 */
export function logout(): void {
  清除状态()
}

/**
 * 取当前令牌。
 *
 * @returns 令牌；未认证时返回空串。
 */
export function currentToken(): string {
  return 令牌.value
}

/**
 * 取当前用户摘要。
 *
 * @returns 用户摘要；未认证时返回 `null`。
 */
export function currentUser(): {
  userId: string
  tenantId: string
  displayName: string
  roles: string[]
} | null {
  return 用户.value
}

/**
 * 是否已认证。
 *
 * @returns 已认证为 `true`。
 */
export function isAuthenticated(): boolean {
  return 已认证.value
}

/**
 * 读存储 —— 载荷不是预期形状时返回 `null`。
 */
function 读取存储(): StoredAuth | null {
  const 原始 = window.sessionStorage.getItem(STORAGE_KEY)
  if (原始 === null) {
    return null
  }
  try {
    const 载荷 = JSON.parse(原始) as Partial<StoredAuth>
    if (typeof 载荷.accessToken !== 'string' || 载荷.accessToken === '') {
      return null
    }
    if (typeof 载荷.expiresIn !== 'number' || typeof 载荷.savedAt !== 'number') {
      return null
    }
    return {
      accessToken: 载荷.accessToken,
      expiresIn: 载荷.expiresIn,
      savedAt: 载荷.savedAt,
      userId: 载荷.userId ?? '',
      tenantId: 载荷.tenantId ?? '',
      displayName: 载荷.displayName ?? '',
      roles: 载荷.roles ?? [],
    }
  } catch {
    return null
  }
}

/** 写存储。 */
function 写入存储(存储: StoredAuth): void {
  window.sessionStorage.setItem(STORAGE_KEY, JSON.stringify(存储))
}

/** 清存储与模块级状态。 */
function 清除状态(): void {
  window.sessionStorage.removeItem(STORAGE_KEY)
  令牌.value = ''
  用户.value = null
}

/**
 * 是否已过期 —— `savedAt + expiresIn × 1000 ≤ now`。
 *
 * @param 存储 落盘的认证信息。
 * @returns 过期为 `true`。
 */
function 已过期(存储: StoredAuth): boolean {
  return 存储.savedAt + 存储.expiresIn * 1000 <= Date.now()
}

/** 把 `ApiError` 变成面向用户的一句话。 */
export function 错误文案(错误: unknown): string {
  if (错误 instanceof ApiError) {
    return 错误.message
  }
  return 错误 instanceof Error ? 错误.message : String(错误)
}
