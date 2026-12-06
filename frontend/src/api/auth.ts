/**
 * 认证接口 —— `POST /api/v1/auth/login`。
 *
 * **请求体只有三字段**（后端契约）：租户编码 / 用户名 / 口令。
 * **不含任何身份字段的输入** —— 身份由服务端解析。
 */

import { request } from './client'
import type { LoginResult } from './types'

/**
 * 登录换取访问令牌。
 *
 * @param tenantCode 租户编码 —— **必填**（用户名只在租户内唯一）。
 * @param username 登录名。
 * @param password 口令。
 * @returns 登录结果。
 * @throws ApiError 凭据错误（401）等后端错误。
 */
export async function login(
  tenantCode: string,
  username: string,
  password: string,
): Promise<LoginResult> {
  const 载荷 = await request<{
    access_token: string
    token_type: string
    expires_in: number
    user_id: string
    tenant_id: string
    display_name: string
    roles: string[]
  }>('/auth/login', {
    method: 'POST',
    body: { tenant_code: tenantCode, username, password },
  })

  return {
    accessToken: 载荷.access_token,
    tokenType: 载荷.token_type,
    expiresIn: 载荷.expires_in,
    userId: 载荷.user_id,
    tenantId: 载荷.tenant_id,
    displayName: 载荷.display_name,
    roles: 载荷.roles ?? [],
  }
}
