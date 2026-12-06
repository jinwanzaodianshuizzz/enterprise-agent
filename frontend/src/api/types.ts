/**
 * 对话契约类型 —— 前端消费的四个端点 + 登录。
 *
 * **形状来自后端**（`backend/src/enterprise_agent/application/api/routers/v1/`）：
 * 会话摘要、消息项、发消息结果、登录结果。
 *
 * **与后端的关系** —— 前端**只声明它用到的字段**，
 * 不复制整份响应；后端多返回字段时前端**不受影响**。
 */

/** 登录结果 —— `POST /api/v1/auth/login`。 */
export interface LoginResult {
  /** 访问令牌 —— 后续请求的 `Authorization: Bearer`。 */
  accessToken: string
  /** 令牌类型 —— 恒为 `Bearer`。 */
  tokenType: string
  /** 有效期（秒）。 */
  expiresIn: number
  /** 当前用户标识。 */
  userId: string
  /** 当前租户标识。 */
  tenantId: string
  /** 当前用户显示名。 */
  displayName: string
  /** 当前用户的角色列表。 */
  roles: string[]
}

/** 会话摘要 —— `GET /api/v1/sessions` 的一项。 */
export interface SessionSummary {
  /** 会话标识（`runtime.agent_session.id`）。 */
  sessionId: string
  /** 会话的 Checkpointer 标识（与 `sessionId` **不同**）。 */
  threadId: string
  /** 标题 —— Phase 1.2 **恒为 `null`**，前端本地派生（ADR-0040 D6）。 */
  title: string | null
  /** 创建时刻（ISO 8601）。 */
  createdAt: string
  /** 最近活跃时刻（ISO 8601）。 */
  updatedAt: string
}

/** 会话列表 —— `GET /api/v1/sessions`。 */
export interface SessionList {
  /** 会话摘要列表（按最近活跃倒序）。 */
  items: SessionSummary[]
  /** 可见会话总数。 */
  total: number
}

/** 新建会话结果 —— `POST /api/v1/sessions`。 */
export interface CreatedSession {
  /** 会话标识。 */
  sessionId: string
  /** Checkpointer 标识。 */
  threadId: string
  /** 创建时刻（ISO 8601）。 */
  createdAt: string
}

/** 单条消息 —— `GET /api/v1/sessions/{id}/messages` 的一项。 */
export interface MessageItem {
  /** 消息标识。 */
  messageId: string
  /** 角色 —— `user` / `assistant` / `system` / `tool`。 */
  role: string
  /** 消息正文。 */
  content: string
  /** 会话内序号 —— 从 1 开始单调递增。 */
  seq: number
  /** 创建时刻（ISO 8601）。 */
  createdAt: string
}

/** 消息历史 —— `GET /api/v1/sessions/{id}/messages`。 */
export interface MessageList {
  /** 消息列表（按 `seq` 升序）。 */
  items: MessageItem[]
  /** 消息条数。 */
  total: number
}

/** 发消息结果 —— `POST /api/v1/sessions/{id}/messages`。 */
export interface SendMessageResult {
  /** 请求追踪 ID —— 与后端日志同源。 */
  requestId: string
  /** 会话标识。 */
  sessionId: string
  /** **助手**消息的标识（不是用户消息的）。 */
  messageId: string
  /** 助手回复正文。 */
  answer: string
  /** 使用的模型名。 */
  model: string
  /** token 用量 —— 后端在无用量时**省略**该字段。 */
  usage?: Record<string, number>
}
