/**
 * 后端调用封装 —— 骨架阶段的最小集。
 *
 * **只做一件事**：探活（`GET /health/ready`）。
 * 业务调用（登录、执行、SSE）属 Phase 1.3 / Phase 2 切片 C，届时再扩。
 *
 * **错误一律抛 `Error`** —— 调用方（组件）据此展示错误；
 * 不静默返回 `null`，免得「后端没起来」被当成「后端说不行」。
 */

/** 探活结果。 */
export interface HealthStatus {
  /** 是否就绪。 */
  ready: boolean
  /** 后端返回的原始载荷（便于排查）。 */
  raw: unknown
}

/**
 * 调后端健康检查。
 *
 * @returns 探活结果。
 * @throws 后端不可达或返回非 2xx 时抛 `Error`。
 */
export async function fetchHealth(): Promise<HealthStatus> {
  const response = await fetch('/health/ready', {
    headers: { Accept: 'application/json' },
  })

  if (!response.ok) {
    throw new Error(`健康检查失败：HTTP ${response.status}`)
  }

  const raw = (await response.json()) as unknown
  return { ready: extractReady(raw), raw }
}

/**
 * 从健康检查载荷里取「是否就绪」。
 *
 * **载荷形状由后端决定**（`docs/api/` 契约），这里做**宽松解析** ——
 * 形状对不上时按「不可用」处理，而不是抛错让页面崩掉。
 */
function extractReady(payload: unknown): boolean {
  if (typeof payload !== 'object' || payload === null) {
    return false
  }
  const candidate = payload as Record<string, unknown>
  return candidate['status'] === 'ready' || candidate['ready'] === true
}
