/**
 * 最小 SSE 客户端 —— 原生 `fetch` + `ReadableStream` 手写解析。
 *
 * **为什么不用原生 `EventSource`** —— 它**不能带 `Authorization` 头**，
 * 而令牌存在 `sessionStorage`（ADR-0040 D5）；改用 `?token=` 传令牌会让
 * 令牌进 URL → 进 Nginx access log → 泄漏（ADR-0042 D14）。
 *
 * **为什么不用第三方 SSE 库** —— 切片 C 的硬约束是**零新增依赖**
 * （ADR-0040 D2 / D4）；SSE 格式简单稳定，手写可控。
 *
 * **断线重连自己实现** —— 原生 `EventSource` 的自动重连在这里用不上
 * （我们走 `fetch`）：指数退避 1s → 2s → 4s → 上限 30s，重连时**手动带**
 * `Last-Event-ID`（值 = 最后收到的事件 `id`，即后端的 `seq`），
 * 服务端据此按 `seq > N` 补发（规格 §11.3 / §13.5）。
 *
 * **本模块只管传输** —— 它不认识 `event_type` 的业务含义；
 * 帧的业务解释在 `api/tasks.ts` 与 `views/ChatView.vue`。
 */

/** 一个已解析完的 SSE 帧。 */
export interface SSEFrame {
  /** 事件名 —— 后端给的是 `event_type`。 */
  event: string
  /** 数据正文 —— 多条 `data:` 行以换行拼接。 */
  data: string
  /** 事件 id —— 后端给的是该事件的 `seq`（空串表示帧里没有 `id:`）。 */
  id: string
}

/** 首次重连前的等待时长（毫秒）。 */
export const 初始退避毫秒 = 1000

/** 重连等待的时长上限（毫秒）。 */
export const 最大退避毫秒 = 30000

/**
 * 计算第 `尝试次数` 次重连要等多久。
 *
 * **序列** —— 1s → 2s → 4s → 8s → 16s → 30s（封顶）→ 30s → …
 *
 * **为什么封顶 30s** —— 指数增长不封顶会等到几十分钟，
 * 用户会觉得「彻底断了」；30s 是「还在努力」的合理上限。
 *
 * @param 尝试次数 从 0 开始的连续失败次数。
 * @returns 等待毫秒数。
 */
export function 计算退避延时(尝试次数: number): number {
  const 基准 = 初始退避毫秒 * 2 ** Math.max(0, Math.trunc(尝试次数))
  return Math.min(基准, 最大退避毫秒)
}

/**
 * 增量 SSE 解析器 —— 喂进去任意切分的文本，吐出解析完的帧。
 *
 * **为什么要增量** —— 网络分片与帧边界**没有对应关系**：
 * 一帧可能跨两个 TCP 包，一个包里也可能挤着三帧。
 * 解析器因此持有**残留缓冲**，只把**遇到空行（`\n\n`）的块**当作完整帧。
 *
 * **注释帧（`:` 开头）被忽略** —— 后端的保活帧就是 `:keepalive\n\n`
 * （规格 §7.3 / 裁决 J3）；它不携带业务事件，浏览器也应自动忽略。
 */
export class SSEParser {
  /** 尚未成帧的残留文本。 */
  private 缓冲 = ''

  /** 落在分片末尾的单个 `\r` —— 它与下一片开头的 `\n` 才组成 CRLF。 */
  private 待补回车 = ''

  /**
   * 喂入一段文本。
   *
   * @param 文本 任意切分的原始文本片段。
   * @returns 本次解析出的完整帧（可能为空数组）。
   */
  push(文本: string): SSEFrame[] {
    const 帧列表: SSEFrame[] = []
    this.缓冲 += this.待补回车 + 文本
    this.待补回车 = ''

    // **归一化 CRLF** —— SSE 规范允许 `\r\n`、`\n`、`\r` 三种换行。
    // 归一化成 `\n` 之后，分帧与切行都只需认一种。
    this.缓冲 = this.缓冲.replace(/\r\n/g, '\n')
    if (this.缓冲.endsWith('\r')) {
      // 分片恰好切在 CRLF 中间 —— 留住 `\r`，等下一片。
      this.待补回车 = '\r'
      this.缓冲 = this.缓冲.slice(0, -1)
    }

    let 位置 = this.缓冲.indexOf('\n\n')
    while (位置 !== -1) {
      const 块 = this.缓冲.slice(0, 位置)
      this.缓冲 = this.缓冲.slice(位置 + 2)
      const 帧 = this.解析块(块)
      if (帧 !== null) {
        帧列表.push(帧)
      }
      位置 = this.缓冲.indexOf('\n\n')
    }

    return 帧列表
  }

  /**
   * 解析一个完整的帧块。
   *
   * @param 块 空行分隔出来的文本块。
   * @returns 帧；该块不含有效数据时返回 `null`。
   */
  private 解析块(块: string): SSEFrame | null {
    const 数据行: string[] = []
    let 事件名 = ''
    let 事件id = ''

    for (const 原始行 of 块.split('\n')) {
      const 行 = 原始行.endsWith('\r') ? 原始行.slice(0, -1) : 原始行

      if (行 === '') {
        continue
      }
      if (行.startsWith(':')) {
        // 注释帧（保活）—— 忽略。
        continue
      }

      const 冒号 = 行.indexOf(':')
      const 字段 = 冒号 === -1 ? 行 : 行.slice(0, 冒号)
      let 值 = 冒号 === -1 ? '' : 行.slice(冒号 + 1)
      if (值.startsWith(' ')) {
        值 = 值.slice(1)
      }

      if (字段 === 'data') {
        数据行.push(值)
      } else if (字段 === 'event') {
        事件名 = 值
      } else if (字段 === 'id') {
        事件id = 值
      }
    }

    if (数据行.length === 0) {
      return null
    }

    const 正文 = 数据行.join('\n')
    if (正文 === '') {
      return null
    }

    return { event: 事件名 || 'message', data: 正文, id: 事件id }
  }
}

/** 响应体的最小结构 —— 只要求能 `getReader()`。 */
export interface SSEBodyReader {
  /** 取下一段数据。 */
  read(): Promise<{ done: boolean; value?: Uint8Array }>
  /** 释放读锁（可选）。 */
  releaseLock?(): void
}

/** `fetch` 的最小响应形状 —— 便于测试时注入假实现。 */
export interface SSEFetchResponse {
  /** HTTP 是否成功。 */
  ok: boolean
  /** HTTP 状态码。 */
  status: number
  /** 响应体（`null` 表示无正文）。 */
  body: { getReader(): SSEBodyReader } | null
}

/** `fetch` 的最小签名 —— 只保留 SSE 用得到的部分。 */
export type SSEFetch = (
  url: string,
  init: { headers: Record<string, string>; signal: AbortSignal },
) => Promise<SSEFetchResponse>

/**
 * **致命**错误 —— 重连没有意义，应当终止订阅循环。
 *
 * **什么时候是致命的** —— 服务端明确拒绝（HTTP 4xx）：
 * 令牌过期、Task 对当前身份不可见（404）。这类错误**重试多少次都一样**，
 * 无限重连只会把一个明确的失败变成一轮静默的轮询。
 *
 * **5xx 与网络故障不算致命** —— 它们是**暂时**的，退避后重连有意义。
 */
export class SSEFatalError extends Error {
  /** 稳定错误码 —— 供调用方分支判断。 */
  readonly code: string
  /** HTTP 状态码。 */
  readonly status: number

  constructor(message: string, status: number, code = 'SSE_FATAL_ERROR') {
    super(message)
    this.name = 'SSEFatalError'
    this.code = code
    this.status = status
  }
}

/** 订阅选项。 */
export interface SSESubscribeOptions {
  /** 完整 URL（调用方负责拼前缀与路径）。 */
  url: string
  /** 访问令牌 —— 走 `Authorization: Bearer` 头（**不进 URL**）。 */
  token: string
  /** 收到一帧时回调。 */
  onEvent: (帧: SSEFrame) => void
  /** 连接建立成功时回调（首次连接与每次重连都会触发）。 */
  onOpen?: () => void
  /** 连接出错时回调（不含「被主动中断」）。 */
  onError?: (错误: unknown) => void
  /** 外部中断信号 —— 组件卸载、取消按钮用。 */
  signal?: AbortSignal
  /** 首连时带上的 `Last-Event-ID`（续传起点）。 */
  lastEventId?: string
  /** 注入 `fetch`（测试用）。 */
  fetchImpl?: SSEFetch
}

/** 订阅句柄。 */
export interface SSEHandle {
  /** 主动断开（并停止重连）。 */
  close(): void
  /** 循环结束（正常结束或被中断）时兑现。 */
  done: Promise<void>
}

/**
 * 建立 SSE 订阅 —— 自动断线重连。
 *
 * **重连语义** —— 连接断开（网络故障、服务端关闭）后按指数退避重试；
 * 每次重连都带上**最后收到的事件 id**，服务端据此补发
 * （`Last-Event-ID` → `seq > N`），因此**不丢不重**（规格 §11.3）。
 *
 * **退避计数在连接成功后归零** —— 网络恢复后第一次失败只等 1s，
 * 不让用户陪着旧账一起等。
 *
 * @param 选项 订阅选项。
 * @returns 订阅句柄。
 */
export function openEventStream(选项: SSESubscribeOptions): SSEHandle {
  const 控制器 = new AbortController()
  const 外部信号 = 选项.signal

  const 中止 = (): void => {
    控制器.abort()
  }

  if (外部信号) {
    if (外部信号.aborted) {
      控制器.abort()
    } else {
      外部信号.addEventListener('abort', 中止, { once: true })
    }
  }

  const 结束 = 运行订阅循环(选项, 控制器.signal).finally(() => {
    外部信号?.removeEventListener('abort', 中止)
  })

  return { close: 中止, done: 结束 }
}

/**
 * 订阅主循环 —— 连接 → 读取 → 断开 → 退避 → 重连。
 *
 * @param 选项 订阅选项。
 * @param signal 内部中断信号。
 */
async function 运行订阅循环(选项: SSESubscribeOptions, signal: AbortSignal): Promise<void> {
  const 取数: SSEFetch = 选项.fetchImpl ?? 默认取数
  let 尝试次数 = 0
  let 最后事件id = 选项.lastEventId ?? ''

  while (!signal.aborted) {
    try {
      const 头: Record<string, string> = { Accept: 'text/event-stream' }
      if (选项.token) {
        头['Authorization'] = `Bearer ${选项.token}`
      }
      if (最后事件id !== '') {
        头['Last-Event-ID'] = 最后事件id
      }

      const 响应 = await 取数(选项.url, { headers: 头, signal })
      if (!响应.ok) {
        if (响应.status >= 400 && 响应.status < 500) {
          // 明确被拒 —— 重试没有意义。
          throw new SSEFatalError(`事件流请求被拒绝：HTTP ${响应.status}`, 响应.status)
        }
        throw new Error(`事件流请求失败：HTTP ${响应.status}`)
      }

      // 连上了 —— 退避计数归零。
      尝试次数 = 0
      选项.onOpen?.()

      await 读取事件流(响应, 选项.onEvent, (事件id) => {
        if (事件id !== '') {
          最后事件id = 事件id
        }
      })

      if (signal.aborted) {
        return
      }
    } catch (错误) {
      if (signal.aborted) {
        return
      }
      选项.onError?.(错误)
      if (错误 instanceof SSEFatalError) {
        // 致命错误 —— 不再重连。
        return
      }
    }

    if (signal.aborted) {
      return
    }

    const 延时 = 计算退避延时(尝试次数)
    尝试次数 += 1
    await 等待(延时, signal)
  }
}

/**
 * 读取响应体并逐帧回调。
 *
 * @param 响应 事件流响应。
 * @param onEvent 帧回调。
 * @param onId 事件 id 回调（用于记住续传锚点）。
 */
async function 读取事件流(
  响应: SSEFetchResponse,
  onEvent: (帧: SSEFrame) => void,
  onId: (事件id: string) => void,
): Promise<void> {
  const 主体 = 响应.body
  if (主体 === null) {
    throw new Error('事件流响应没有可读正文')
  }

  const 读取器 = 主体.getReader()
  const 解码器 = new TextDecoder()
  const 解析器 = new SSEParser()

  try {
    for (;;) {
      const 结果 = await 读取器.read()
      if (结果.done) {
        break
      }
      if (结果.value === undefined) {
        continue
      }
      const 文本 = 解码器.decode(结果.value, { stream: true })
      for (const 帧 of 解析器.push(文本)) {
        if (帧.id !== '') {
          onId(帧.id)
        }
        onEvent(帧)
      }
    }
  } finally {
    读取器.releaseLock?.()
  }
}

/**
 * 默认 `fetch` 适配 —— 抹平浏览器 `Response` 与本模块最小形状的差异。
 *
 * @param url 请求地址。
 * @param init 请求参数。
 * @returns 最小形状的响应。
 */
async function 默认取数(url: string, init: { headers: Record<string, string>; signal: AbortSignal }) {
  const 响应 = await fetch(url, { headers: init.headers, signal: init.signal })
  return 响应 as unknown as SSEFetchResponse
}

/**
 * 等待一段时间 —— 中断时**立即**结束等待。
 *
 * @param 毫秒 等待时长。
 * @param signal 中断信号。
 */
function 等待(毫秒: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    if (signal.aborted) {
      resolve()
      return
    }

    const 中止 = (): void => {
      clearTimeout(定时器)
      resolve()
    }
    const 定时器 = setTimeout(() => {
      signal.removeEventListener('abort', 中止)
      resolve()
    }, 毫秒)

    signal.addEventListener('abort', 中止, { once: true })
  })
}
