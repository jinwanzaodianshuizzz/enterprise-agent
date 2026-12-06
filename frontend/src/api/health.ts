/**
 * 探活 —— `GET /health/ready`。
 *
 * **与业务调用分开** —— 探活路径**不带** `/api/v1` 前缀
 * （后端 `EA_HEALTH_PREFIX` 默认 `/health`），且**不需要令牌**。
 *
 * **用途** —— 登录页显示后端连通状态：
 * 「后端没起」与「口令错了」是两回事，不该让用户猜。
 */

/** 探活结果。 */
export interface HealthStatus {
  /** 是否就绪。 */
  ready: boolean
}

/**
 * 调后端健康检查。
 *
 * @returns 探活结果。
 * @throws Error 后端不可达或返回非 2xx。
 */
export async function fetchHealth(): Promise<HealthStatus> {
  const 响应 = await fetch('/health/ready', {
    headers: { Accept: 'application/json' },
  })

  if (!响应.ok) {
    throw new Error(`健康检查失败：HTTP ${响应.status}`)
  }

  const 载荷 = (await 响应.json()) as unknown
  return { ready: 取就绪(载荷) }
}

/**
 * 从健康检查载荷里取「是否就绪」。
 *
 * **宽松解析** —— 形状对不上时按「不可用」处理，
 * 而不是抛错让页面崩掉。
 */
function 取就绪(载荷: unknown): boolean {
  if (typeof 载荷 !== 'object' || 载荷 === null) {
    return false
  }
  const 候选 = 载荷 as Record<string, unknown>
  return 候选['status'] === 'ready' || 候选['ready'] === true
}
