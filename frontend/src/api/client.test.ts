/**
 * HTTP 封装的单元测试 —— 统一错误信封的解析（ADR-0040 D2）。
 *
 * **测纯逻辑** —— 不起服务器、不发真请求。
 */

import { describe, expect, it } from 'vitest'

import { ApiError, parseErrorEnvelope } from './client'

describe('统一错误信封解析', () => {
  it('逐字取用信封里的字段', () => {
    const 错误 = parseErrorEnvelope(
      {
        error: {
          code: 'AUTHENTICATION_ERROR',
          category: 'AUTHENTICATION_ERROR',
          message: '凭据无效',
          request_id: 'req-1',
          details: { fields: [] },
        },
      },
      401,
    )

    expect(错误.code).toBe('AUTHENTICATION_ERROR')
    expect(错误.category).toBe('AUTHENTICATION_ERROR')
    expect(错误.message).toBe('凭据无效')
    expect(错误.requestId).toBe('req-1')
    expect(错误.status).toBe(401)
    expect(错误.details).toEqual({ fields: [] })
  })

  it('缺字段时逐个回退 —— 不整包丢弃', () => {
    const 错误 = parseErrorEnvelope({ error: { message: '出了点问题' } }, 500)

    expect(错误.message).toBe('出了点问题')
    expect(错误.code).toBe('HTTP_ERROR')
    expect(错误.category).toBe('INTERNAL_ERROR')
    expect(错误.requestId).toBe('')
  })

  it('载荷不是信封时给出兜底错误', () => {
    const 错误 = parseErrorEnvelope({ oops: true }, 502)

    expect(错误.code).toBe('HTTP_ERROR')
    expect(错误.message).toBe('请求失败：HTTP 502')
  })

  it('载荷为 null 时给出兜底错误', () => {
    const 错误 = parseErrorEnvelope(null, 404)

    expect(错误.code).toBe('HTTP_ERROR')
    expect(错误.message).toBe('请求失败：HTTP 404')
  })

  it('错误是 Error 的实例 —— 调用方可统一 catch', () => {
    expect(parseErrorEnvelope({ error: {} }, 500)).toBeInstanceOf(ApiError)
  })
})
