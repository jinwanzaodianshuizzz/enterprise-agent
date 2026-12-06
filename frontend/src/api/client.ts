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
export interface 健康状态 {
  /** 是否就绪。 */
  就绪: boolean
  /** 后端返回的原始载荷（便于排查）。 */
  原始: unknown
}

/**
 * 调后端健康检查。
 *
 * @returns 探活结果。
 * @throws 后端不可达或返回非 2xx 时抛 `Error`。
 */
export async function fetchHealth(): Promise<健康状态> {
  const 响应 = await fetch('/health/ready', {
    headers: { Accept: 'application/json' },
  })

  if (!响应.ok) {
    throw new Error(`健康检查失败：HTTP ${响应.status}`)
  }

  const 原始 = (await 响应.json()) as unknown
  return { 就绪: 提取就绪(原始), 原始 }
}

/**
 * 从健康检查载荷里取「是否就绪」。
 *
 * **载荷形状由后端决定**（`docs/api/` 契约），这里做**宽松解析** ——
 * 形状对不上时按「不可用」处理，而不是抛错让页面崩掉。
 */
function 提取就绪(载荷: unknown): boolean {
  if (typeof 载荷 !== 'object' || 载荷 === null) {
    return false
  }
  const 候选 = 载荷 as Record<string, unknown>
  return 候选['status'] === 'ready' || 候选['ready'] === true
}
