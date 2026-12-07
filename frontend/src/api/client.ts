/**
 * HTTP 封装 —— 浏览器原生 `fetch` 的薄封装（ADR-0040 D2）。
 *
 * **职责只有四件**：
 * 1. 拼 URL（前缀 `/api/v1`）；
 * 2. 注入 `Authorization: Bearer`；
 * 3. 把后端的**统一错误信封**解析成 `ApiError`；
 * 4. 把**网络故障**翻译成面向用户的文案。
 *
 * **为什么不用 `axios`** —— `fetch` 在目标浏览器上已是标准；
 * 本阶段需要的能力（JSON 收发、头注入、状态码分支）几十行即可覆盖，
 * 而 `axios` 带来的是额外体积与一套要额外学的拦截器语义。
 *
 * **不设自定义超时** —— `POST /sessions/{id}/messages` 的耗时取决于
 * **模型调用**，后端已有 `EA_AGENT_EXECUTION_TIMEOUT_SECONDS` 兜底；
 * 前端再加一层只会与后端口径打架。
 */

/** 后端 API 前缀 —— 与后端 `EA_API_PREFIX` 的默认值一致。 */
export const API_PREFIX = '/api/v1'

/**
 * 拼出带前缀的完整 URL。
 *
 * **为什么单独导出** —— SSE 端点不走 `request()`（它要的是**流式响应体**，
 * 不是一次性 JSON），但**前缀约定必须与其它端点一致** —— 前缀只此一处定义，
 * 避免两套 URL 规则漂移。
 *
 * @param path 相对路径 —— **不含** `/api/v1` 前缀。
 * @returns 完整 URL。
 */
export function apiUrl(path: string): string {
  return `${API_PREFIX}${path}`
}

/**
 * 后端返回的错误。
 *
 * **字段逐字对应统一错误信封**（`docs/api/http-error-envelope.md`）：
 * `code` / `category` / `message` / `request_id`。
 *
 * **前端按 `code` 分支，不看 `message` 文本** —— `message` 是面向用户的描述，
 * 文案会变。
 */
export class ApiError extends Error {
  /** 稳定错误码 —— 供调用方分支判断。 */
  readonly code: string
  /** 统一错误分类。 */
  readonly category: string
  /** HTTP 状态码。 */
  readonly status: number
  /** 请求追踪 ID —— 与后端日志一一对应。 */
  readonly requestId: string
  /** 面向调用方的补充明细（可选）。 */
  readonly details?: unknown

  constructor(init: {
    code: string
    category: string
    message: string
    status: number
    requestId: string
    details?: unknown
  }) {
    super(init.message)
    this.name = 'ApiError'
    this.code = init.code
    this.category = init.category
    this.status = init.status
    this.requestId = init.requestId
    this.details = init.details
  }
}

/** 请求选项。 */
export interface RequestOptions {
  /** HTTP 方法 —— 默认 `GET`。 */
  method?: 'GET' | 'POST'
  /** 请求体 —— 会被 JSON 序列化。 */
  body?: unknown
  /** 访问令牌 —— 有值时注入 `Authorization: Bearer`。 */
  token?: string
  /** 中断信号 —— 透传给 `fetch`，供取消与组件卸载使用。 */
  signal?: AbortSignal
}

/**
 * 解析统一错误信封。
 *
 * **逐字取用，逐个回退** —— 缺 `category` 的错误**仍然值得显示**，
 * 不能因为信封不完整就整包丢弃。
 *
 * @param payload 响应体（已解析的 JSON，或解析失败时的原始值）。
 * @param status HTTP 状态码。
 * @returns 解析出的错误。
 */
export function parseErrorEnvelope(payload: unknown, status: number): ApiError {
  const 信封 = 取信封(payload)

  if (信封 === null) {
    return new ApiError({
      code: 'HTTP_ERROR',
      category: 'INTERNAL_ERROR',
      message: `请求失败：HTTP ${status}`,
      status,
      requestId: '',
    })
  }

  return new ApiError({
    code: 字符串(信封['code'], 'HTTP_ERROR'),
    category: 字符串(信封['category'], 'INTERNAL_ERROR'),
    message: 字符串(信封['message'], `请求失败：HTTP ${status}`),
    status,
    requestId: 字符串(信封['request_id'], ''),
    details: 信封['details'],
  })
}

/**
 * 发一次 API 请求。
 *
 * @param path 相对路径 —— **不含** `/api/v1` 前缀。
 * @param options 方法 / 请求体 / 令牌。
 * @returns 解析后的响应体。
 * @throws ApiError 非 2xx、网络故障或响应体不可解析。
 */
export async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const { method = 'GET', body, token, signal } = options

  const 头: Record<string, string> = { Accept: 'application/json' }
  if (body !== undefined) {
    头['Content-Type'] = 'application/json'
  }
  if (token) {
    头['Authorization'] = `Bearer ${token}`
  }

  let 响应: Response
  try {
    响应 = await fetch(apiUrl(path), {
      method,
      headers: 头,
      body: body === undefined ? undefined : JSON.stringify(body),
      signal,
    })
  } catch (错误) {
    // **主动中断不是网络故障** —— 中止由调用方发起
    // （取消按钮、组件卸载），不该被翻译成「连不上后端」。
    if (是中断(错误)) {
      throw 错误
    }
    // **网络故障** —— 连不上后端。这不是「后端说不行」，
    // 是「压根没连上」，文案要能指导用户去查后端。
    throw new ApiError({
      code: 'NETWORK_ERROR',
      category: 'UPSTREAM_ERROR',
      message: '无法连接后端服务，请确认后端已启动。',
      status: 0,
      requestId: '',
    })
  }

  let 载荷: unknown
  try {
    载荷 = await 读载荷(响应)
  } catch (错误) {
    // **读体期间被中断** —— 同样原样抛出，不伪装成网络故障。
    if (是中断(错误)) {
      throw 错误
    }
    throw new ApiError({
      code: 'NETWORK_ERROR',
      category: 'UPSTREAM_ERROR',
      message: '无法连接后端服务，请确认后端已启动。',
      status: 0,
      requestId: '',
    })
  }

  if (!响应.ok) {
    throw parseErrorEnvelope(载荷, 响应.status)
  }

  return 载荷 as T
}

/**
 * 读响应体 —— **不因解析失败而崩**。
 *
 * 后端 204 / 空响应体是合法情形；JSON 解析失败时返回 `null`，
 * 由调用方按类型断言处理。
 */
async function 读载荷(响应: Response): Promise<unknown> {
  const 文本 = await 响应.text()
  if (文本 === '') {
    return null
  }
  try {
    return JSON.parse(文本) as unknown
  } catch {
    return null
  }
}

/**
 * 取错误信封 —— 载荷不是预期形状时返回 `null`。
 */
function 取信封(payload: unknown): Record<string, unknown> | null {
  if (typeof payload !== 'object' || payload === null) {
    return null
  }
  const 外层 = payload as Record<string, unknown>
  const 内层 = 外层['error']
  if (typeof 内层 !== 'object' || 内层 === null) {
    return null
  }
  return 内层 as Record<string, unknown>
}

/**
 * 取字符串字段 —— 非字符串时回退到默认值。
 */
function 字符串(值: unknown, 兜底: string): string {
  return typeof 值 === 'string' && 值 !== '' ? 值 : 兜底
}

/**
 * 判断是不是**主动中断**抛出的错误。
 *
 * **为什么要单独判** —— `AbortController.abort()` 触发的 `fetch` 拒绝
 * 若被翻译成「无法连接后端」，用户点「停止」会看到一条莫名其妙的报错。
 *
 * @param 错误 捕获到的异常。
 * @returns 是中断返回 `true`。
 */
function 是中断(错误: unknown): boolean {
  if (typeof DOMException !== 'undefined' && 错误 instanceof DOMException) {
    return 错误.name === 'AbortError'
  }
  return (
    typeof 错误 === 'object' &&
    错误 !== null &&
    (错误 as { name?: unknown }).name === 'AbortError'
  )
}
