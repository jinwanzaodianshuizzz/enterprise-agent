/**
 * SSE 客户端的单元测试 —— 帧解析与退避重连（Phase 2.0c · EA-2C0-T07）。
 *
 * **测纯逻辑** —— 帧解析器与退避序列都不需要网络；
 * 重连行为用**注入的假 `fetch`** 与**假定时器**驱动，不真等 30 秒。
 */

import { afterEach, describe, expect, it, vi } from 'vitest'

import {
  SSEFatalError,
  SSEParser,
  计算退避延时,
  openEventStream,
  type SSEFetch,
  type SSEFetchResponse,
} from './sse'

afterEach(() => {
  vi.useRealTimers()
})

describe('SSE 帧解析器', () => {
  it('解析 data / event / id 三个字段', () => {
    const 解析器 = new SSEParser()

    const 帧 = 解析器.push(
      'id: 7\nevent: MESSAGE_COMPLETED\ndata: {"seq":7,"event_type":"MESSAGE_COMPLETED"}\n\n',
    )

    expect(帧).toHaveLength(1)
    expect(帧[0].event).toBe('MESSAGE_COMPLETED')
    expect(帧[0].id).toBe('7')
    expect(帧[0].data).toBe('{"seq":7,"event_type":"MESSAGE_COMPLETED"}')
  })

  it('忽略以冒号开头的注释帧（保活帧）', () => {
    const 解析器 = new SSEParser()

    const 帧 = 解析器.push(':keepalive\n\n')

    expect(帧).toHaveLength(0)
  })

  it('注释帧与业务帧混在同一批里时，只吐业务帧', () => {
    const 解析器 = new SSEParser()

    const 帧 = 解析器.push(
      ':keepalive\n\nid: 1\nevent: TASK_STARTED\ndata: {}\n\n:keepalive\n\n',
    )

    expect(帧).toHaveLength(1)
    expect(帧[0].event).toBe('TASK_STARTED')
  })

  it('按空行分帧 —— 一次可吐出多帧', () => {
    const 解析器 = new SSEParser()

    const 帧 = 解析器.push(
      'id: 1\nevent: TASK_STARTED\ndata: {}\n\nid: 2\nevent: LLM_STARTED\ndata: {}\n\n',
    )

    expect(帧.map((项) => 项.event)).toEqual(['TASK_STARTED', 'LLM_STARTED'])
  })

  it('跨分片边界也能拼出完整帧 —— 半帧先不吐', () => {
    const 解析器 = new SSEParser()

    expect(解析器.push('id: 3\nevent: TASK_COMPLE')).toHaveLength(0)
    const 帧 = 解析器.push('TED\ndata: {}\n\n')

    expect(帧).toHaveLength(1)
    expect(帧[0].event).toBe('TASK_COMPLETED')
    expect(帧[0].id).toBe('3')
  })

  it('多条 data 行以换行拼接', () => {
    const 解析器 = new SSEParser()

    const 帧 = 解析器.push('data: 第一行\ndata: 第二行\n\n')

    expect(帧).toHaveLength(1)
    expect(帧[0].data).toBe('第一行\n第二行')
  })

  it('没有 data 行的帧不产出事件', () => {
    const 解析器 = new SSEParser()

    expect(解析器.push('event: TASK_STARTED\nid: 1\n\n')).toHaveLength(0)
  })

  it('容忍 CRLF 换行', () => {
    const 解析器 = new SSEParser()

    const 帧 = 解析器.push('id: 9\r\nevent: ERROR\r\ndata: {}\r\n\r\n')

    expect(帧).toHaveLength(1)
    expect(帧[0].event).toBe('ERROR')
    expect(帧[0].id).toBe('9')
  })

  it('CRLF 恰好切在分片边界上也能拼出完整帧', () => {
    const 解析器 = new SSEParser()

    expect(解析器.push('id: 9\r')).toHaveLength(0)
    const 帧 = 解析器.push('\nevent: ERROR\r\ndata: {}\r\n\r\n')

    expect(帧).toHaveLength(1)
    expect(帧[0].event).toBe('ERROR')
    expect(帧[0].id).toBe('9')
  })

  it('任意分片边界都能拼出完整帧 —— 含多字节字符被切开', () => {
    const 编码 = new TextEncoder()
    const 原文 = 'data: {"content":"答案"}\n\n'
    const 字节 = 编码.encode(原文)

    const 解析器 = new SSEParser()
    const 解码器 = new TextDecoder()
    const 帧列表 = []

    // 逐字节喂 —— 分片边界可以落在多字节字符中间，
    // 这是真实网络分片最容易踩的坑。
    for (const 字节片 of 字节) {
      const 分片 = new Uint8Array([字节片])
      帧列表.push(...解析器.push(解码器.decode(分片, { stream: true })))
    }

    expect(帧列表).toHaveLength(1)
    expect(帧列表[0].data).toBe('{"content":"答案"}')
  })
})

describe('退避重连的延时序列', () => {
  it('按 1s → 2s → 4s 指数增长', () => {
    expect(计算退避延时(0)).toBe(1000)
    expect(计算退避延时(1)).toBe(2000)
    expect(计算退避延时(2)).toBe(4000)
  })

  it('上限 30 秒 —— 不无限增长', () => {
    expect(计算退避延时(5)).toBe(30000)
    expect(计算退避延时(50)).toBe(30000)
  })
})

describe('订阅循环', () => {
  /**
   * 造一个假响应 —— 正文读完即「断开」。
   *
   * @param 文本 依次吐出的文本片段。
   * @returns 假响应。
   */
  function 假响应(文本: string[]): SSEFetchResponse {
    let 序号 = 0
    return {
      ok: true,
      status: 200,
      body: {
        getReader: () => ({
          read: async () => {
            if (序号 < 文本.length) {
              const 值 = new TextEncoder().encode(文本[序号])
              序号 += 1
              return { done: false, value: 值 }
            }
            return { done: true }
          },
        }),
      },
    }
  }

  it('断开后自动重连 —— 间隔按退避序列递增', async () => {
    vi.useFakeTimers()

    const 时刻表: number[] = []
    const 取数: SSEFetch = async () => {
      时刻表.push(Date.now())
      throw new Error('连接断开')
    }

    const 句柄 = openEventStream({
      url: '/api/v1/sessions/s1/tasks/t1/events',
      token: 'token-1',
      onEvent: () => {},
      onError: () => {},
      fetchImpl: 取数,
    })

    await vi.advanceTimersByTimeAsync(0)
    await vi.advanceTimersByTimeAsync(1000)
    await vi.advanceTimersByTimeAsync(2000)
    await vi.advanceTimersByTimeAsync(4000)

    句柄.close()
    await 句柄.done

    // 三次失败 → 等待 1s、2s、4s 后各重连一次，共四次尝试。
    expect(时刻表).toHaveLength(4)
    expect(时刻表[1] - 时刻表[0]).toBe(1000)
    expect(时刻表[2] - 时刻表[1]).toBe(2000)
    expect(时刻表[3] - 时刻表[2]).toBe(4000)
  })

  it('重连时手动带上 Last-Event-ID —— 值是最后收到的事件 id', async () => {
    vi.useFakeTimers()

    const 请求头表: Record<string, string>[] = []
    let 已连接 = 0

    const 取数: SSEFetch = async (_url, init) => {
      请求头表.push(init.headers)
      已连接 += 1
      if (已连接 === 1) {
        return 假响应(['id: 5\nevent: TASK_STARTED\ndata: {}\n\n'])
      }
      throw new Error('连接断开')
    }

    const 句柄 = openEventStream({
      url: '/api/v1/sessions/s1/tasks/t1/events',
      token: 'token-1',
      onEvent: () => {},
      onError: () => {},
      fetchImpl: 取数,
    })

    await vi.advanceTimersByTimeAsync(0)
    await vi.advanceTimersByTimeAsync(1000)

    句柄.close()
    await 句柄.done

    expect(请求头表).toHaveLength(2)
    // 首次连接还没有锚点 —— 不带该头。
    expect(请求头表[0]['Last-Event-ID']).toBeUndefined()
    expect(请求头表[1]['Last-Event-ID']).toBe('5')
  })

  it('鉴权令牌走 Authorization 头 —— 不进 URL', async () => {
    vi.useFakeTimers()

    const 请求地址: string[] = []
    const 请求头表: Record<string, string>[] = []

    const 取数: SSEFetch = async (url, init) => {
      请求地址.push(url)
      请求头表.push(init.headers)
      return 假响应([])
    }

    const 句柄 = openEventStream({
      url: '/api/v1/sessions/s1/tasks/t1/events',
      token: 'token-1',
      onEvent: () => {},
      onError: () => {},
      fetchImpl: 取数,
    })

    await vi.advanceTimersByTimeAsync(0)
    句柄.close()
    await 句柄.done

    expect(请求地址[0]).not.toContain('token-1')
    expect(请求头表[0]['Authorization']).toBe('Bearer token-1')
  })

  it('4xx 是致命错误 —— 报错后不再重连', async () => {
    vi.useFakeTimers()

    let 次数 = 0
    const 错误表: unknown[] = []

    const 取数: SSEFetch = async () => {
      次数 += 1
      return { ok: false, status: 404, body: null }
    }

    const 句柄 = openEventStream({
      url: '/api/v1/sessions/s1/tasks/t1/events',
      token: 'token-1',
      onEvent: () => {},
      onError: (错误) => 错误表.push(错误),
      fetchImpl: 取数,
    })

    await vi.advanceTimersByTimeAsync(5000)
    await 句柄.done

    expect(次数).toBe(1)
    expect(错误表[0]).toBeInstanceOf(SSEFatalError)
  })

  it('外部中断后不再重连 —— 且不再回调错误', async () => {
    vi.useFakeTimers()

    const 错误表: unknown[] = []
    const 控制器 = new AbortController()

    const 取数: SSEFetch = async () => {
      throw new Error('连接断开')
    }

    const 句柄 = openEventStream({
      url: '/api/v1/sessions/s1/tasks/t1/events',
      token: 'token-1',
      onEvent: () => {},
      onError: (错误) => 错误表.push(错误),
      signal: 控制器.signal,
      fetchImpl: 取数,
    })

    await vi.advanceTimersByTimeAsync(0)
    const 次数此时 = 错误表.length
    控制器.abort()
    await vi.advanceTimersByTimeAsync(5000)
    await 句柄.done

    expect(错误表).toHaveLength(次数此时)
  })
})
