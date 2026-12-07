<script setup lang="ts">
/**
 * 聊天主界面 —— Phase 1.3 的汇合点 + Phase 2.0c 切片 C 的事件驱动渲染。
 *
 * **左栏**：会话列表 + 新建会话 + 退出登录；
 * **右栏**：当前会话的消息历史 + 输入发送。
 *
 * **消息列表以服务端事实为准**（ADR-0040 D7）——
 * 发完消息**回源重拉**历史，不做本地乐观拼接。
 *
 * **标题懒派生**（ADR-0040 D6）——
 * 未打开过的会话显示「新会话」；打开后由首条用户消息派生并就地回填。
 *
 * **Phase 2.0c 的改造**（ADR-0042 D2 / D14）：
 *
 * ```text
 * 旧：POST /sessions/{id}/messages  → 阻塞 → 直接拿到答案
 * 新：POST /sessions/{id}/tasks     → 202 + {task_id}
 *                                 → 立即建立 SSE 订阅
 *                                 → 事件驱动渲染
 *                                 → 收到 MESSAGE_COMPLETED → 回源重拉校准
 * ```
 *
 * **为什么 SSE 客户端自己实现重连** —— 原生 `EventSource` 不能带
 * `Authorization` 头，`?token=` 会让令牌进 URL → 进 access log
 * （ADR-0042 D14）；详见 `api/sse.ts`。
 */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'

import { ApiError } from '../api/client'
import {
  createSession as 调建会话,
  listMessages as 调取消息,
  listSessions as 调列会话,
} from '../api/sessions'
import {
  cancelTask as 调取消任务,
  createTask as 调建任务,
  subscribeTaskEvents as 调订阅事件,
} from '../api/tasks'
import type { SSEHandle } from '../api/sse'
import { SSEFatalError } from '../api/sse'
import type { MessageItem, SessionSummary, TaskEvent } from '../api/types'
import MessageThread from '../components/MessageThread.vue'
import SessionSidebar from '../components/SessionSidebar.vue'
import { currentToken, currentUser, logout } from '../composables/useAuth'
import { deriveSessionTitle } from '../utils/session-title'

const 路由 = useRouter()

const 会话列表 = ref<SessionSummary[]>([])
const 标题表 = ref<Record<string, string>>({})
const 当前会话ID = ref('')
const 消息列表 = ref<MessageItem[]>([])
const 发送中 = ref(false)
const 建会话中 = ref(false)

/** 是否有一个正在执行的任务 —— 决定「停止」按钮是否可见。 */
const 生成中 = ref(false)
/** 状态文案 —— 如「正在思考」「已停止」。 */
const 状态文案 = ref('')
/** `MESSAGE_COMPLETED` 带来的完整答案 —— 用于**即时渲染**。 */
const 流式内容 = ref('')
/** `MESSAGE_COMPLETED` 带来的助手消息标识 —— 用于判断服务端是否已落库。 */
const 流式消息ID = ref('')
/** 当前任务的标识 —— 取消时用。 */
const 当前任务ID = ref('')
/** 当前任务创建请求的 `request_id` —— 错误展示时回显（沿用 Phase 1.3 口径）。 */
const 当前请求ID = ref('')

const 错误信息 = ref('')
const 错误码 = ref('')
const 错误追踪ID = ref('')

/** SSE 订阅句柄 —— 切换会话 / 组件卸载 / 取消时断开。 */
let 订阅句柄: SSEHandle | null = null
/** SSE 的外部中断信号源。 */
let 中断控制器: AbortController | null = null
/** 回源重拉的序号 —— 用于丢弃乱序返回的过期响应。 */
let 重拉序号 = 0

onMounted(async () => {
  await 载入会话列表()
})

onBeforeUnmount(() => {
  断开订阅()
})

/**
 * **即时渲染内容** —— 只在服务端尚未落库该助手消息时才显示。
 *
 * **为什么要这个条件** —— `MESSAGE_COMPLETED` 到达时服务端**已经**落库了
 * 助手消息（规格 D2 / 裁决 J2），回源重拉后消息列表里就有了它。
 * 若临时内容与列表内容同时渲染，会出现**两份一样的答案**。
 * 这里让临时内容在服务端版本出现后**自动让位**。
 */
const 即时内容 = computed(() => {
  if (流式内容.value === '') {
    return ''
  }
  const 已落库 = 消息列表.value.some((消息) =>
    流式消息ID.value !== ''
      ? 消息.role === 'assistant' && 消息.messageId === 流式消息ID.value
      : 消息.role === 'assistant' && 消息.content === 流式内容.value,
  )
  return 已落库 ? '' : 流式内容.value
})

/** 载入会话列表。 */
async function 载入会话列表(): Promise<void> {
  try {
    const 结果 = await 调列会话(currentToken())
    会话列表.value = 结果.items
    清除错误()
  } catch (错误) {
    记录错误(错误)
  }
}

/** 新建会话 —— 刷新列表并选中。 */
async function 新建会话(): Promise<void> {
  if (建会话中.value) {
    return
  }
  建会话中.value = true
  try {
    const 新会话 = await 调建会话(currentToken())
    await 载入会话列表()
    await 选中会话(新会话.sessionId)
    清除错误()
  } catch (错误) {
    记录错误(错误)
  } finally {
    建会话中.value = false
  }
}

/** 选中会话 —— 拉消息历史并派生标题。 */
async function 选中会话(会话ID: string): Promise<void> {
  // 切会话意味着上一个任务的订阅不再有意义 —— 先断开。
  断开订阅()
  复位生成态()

  当前会话ID.value = 会话ID
  try {
    const 结果 = await 调取消息(currentToken(), 会话ID)
    消息列表.value = 结果.items
    标题表.value = {
      ...标题表.value,
      [会话ID]: deriveSessionTitle(结果.items),
    }
    清除错误()
  } catch (错误) {
    消息列表.value = []
    记录错误(错误)
  }
}

/**
 * 发送消息 —— 改走**异步** Task 端点（ADR-0042 D2）。
 *
 * **流程** ——
 * 1. `POST /sessions/{id}/tasks` → 202 + `task_id`；
 * 2. **立刻**回源重拉消息列表（用户消息与 Task 同事务落库，
 *    202 返回时已可见）；
 * 3. 立刻建立 SSE 订阅 → 事件驱动渲染。
 *
 * @param 内容 用户输入。
 */
async function 发送消息(内容: string): Promise<void> {
  if (发送中.value || 生成中.value || 当前会话ID.value === '') {
    return
  }
  发送中.value = true
  try {
    const 受理 = await 调建任务(currentToken(), 当前会话ID.value, 内容)

    当前任务ID.value = 受理.taskId
    当前请求ID.value = 受理.requestId
    生成中.value = true
    状态文案.value = '正在思考'
    流式内容.value = ''
    流式消息ID.value = ''
    清除错误()

    // 用户消息已落库 —— 立刻回源重拉，让用户看到自己刚发的话。
    await 回源重拉消息()
    if (生成中.value) {
      建立订阅(受理.taskId)
    }
  } catch (错误) {
    记录错误(错误)
    复位生成态()
  } finally {
    发送中.value = false
  }
}

/**
 * 回源重拉消息列表 —— **服务端事实为准**（ADR-0040 D7）。
 *
 * **不回填本地猜测的 `seq`** —— `seq` 由服务端分配，
 * 本地拼的消息与服务端事实会冲突。
 *
 * **用序号丢弃过期结果** —— 一次执行会触发多次重拉
 * （`MESSAGE_COMPLETED`、`TASK_COMPLETED`、取消后各一次），
 * 它们的响应可能**乱序到达**；晚到的旧响应若覆盖新结果，
 * 列表会「倒退」。
 */
async function 回源重拉消息(): Promise<void> {
  const 会话ID = 当前会话ID.value
  if (会话ID === '') {
    return
  }
  重拉序号 += 1
  const 本次序号 = 重拉序号
  try {
    const 结果 = await 调取消息(currentToken(), 会话ID)
    // 会话可能在重拉期间被切走，或已有更新的结果返回 —— 丢弃过期结果。
    if (会话ID !== 当前会话ID.value || 本次序号 !== 重拉序号) {
      return
    }
    消息列表.value = 结果.items
    标题表.value = {
      ...标题表.value,
      [会话ID]: deriveSessionTitle(结果.items),
    }
  } catch (错误) {
    记录错误(错误)
  }
}

/**
 * 建立 SSE 订阅 —— 订阅建立后由事件驱动渲染。
 *
 * @param 任务ID 任务标识。
 */
function 建立订阅(任务ID: string): void {
  断开订阅()

  中断控制器 = new AbortController()
  const 会话ID = 当前会话ID.value

  订阅句柄 = 调订阅事件(
    currentToken(),
    会话ID,
    任务ID,
    (事件) => {
      处理事件(事件)
    },
    (错误) => {
      处理订阅错误(错误)
    },
    () => {
      // 连上了 —— 撤掉「正在重连」的提示。
      if (状态文案.value === '连接中断，正在重连…') {
        状态文案.value = '正在思考'
      }
    },
    中断控制器.signal,
  )
}

/**
 * 处理订阅错误。
 *
 * **区分两类** ——
 * - **致命**（4xx：令牌失效、不可见）→ 报错并停止生成态；
 * - **网络抖动** → 客户端正在按指数退避重连，只提示一句，**不打断**。
 *
 * @param 错误 错误对象。
 */
function 处理订阅错误(错误: unknown): void {
  if (错误 instanceof SSEFatalError) {
    // 明确被拒（令牌失效 / 不可见）—— 重连也没用，直接报错收场。
    错误信息.value = '无法订阅任务事件流，请重新登录后重试。'
    错误码.value = 错误.code
    错误追踪ID.value = 当前请求ID.value
    复位生成态()
    return
  }

  if (错误 instanceof ApiError) {
    错误信息.value = 错误.message
    错误码.value = 错误.code
    错误追踪ID.value = 错误.requestId
    return
  }

  // 网络抖动 —— 客户端正按指数退避重连，只提示一句，**不打断**。
  if (生成中.value) {
    状态文案.value = '连接中断，正在重连…'
  }
}

/**
 * 处理一条任务事件 —— **事件驱动的渲染中枢**。
 *
 * | 事件 | 行为 |
 * |---|---|
 * | `TASK_STARTED` | 「正在思考」 |
 * | `LLM_STARTED` | 「模型生成中」 |
 * | `LLM_COMPLETED` | 「整理回答中」 |
 * | `MESSAGE_COMPLETED` | **即时渲染** + 回源重拉校准 |
 * | `TASK_COMPLETED` | 结束流、清理状态 |
 * | `TASK_FAILED` / `ERROR` | 显示可读错误（带 `code` 与 `request_id`） |
 * | `TASK_CANCELLED` | 「已停止」、结束流 |
 *
 * @param 事件 任务事件。
 */
function 处理事件(事件: TaskEvent): void {
  switch (事件.eventType) {
    case 'TASK_STARTED':
      状态文案.value = '正在思考'
      break

    case 'LLM_STARTED':
      状态文案.value = '模型生成中'
      break

    case 'LLM_COMPLETED':
      状态文案.value = '整理回答中'
      break

    case 'MESSAGE_COMPLETED':
      处理消息完成(事件)
      break

    case 'TASK_COMPLETED':
      状态文案.value = ''
      生成中.value = false
      断开订阅()
      void 回源重拉消息()
      break

    case 'TASK_CANCELLED':
      状态文案.value = '已停止'
      生成中.value = false
      断开订阅()
      void 回源重拉消息()
      break

    case 'TASK_FAILED':
      状态文案.value = ''
      生成中.value = false
      断开订阅()
      记录任务错误(事件, '任务执行失败，请稍后重试。')
      void 回源重拉消息()
      break

    case 'ERROR':
      状态文案.value = ''
      生成中.value = false
      断开订阅()
      记录任务错误(事件, '执行过程中出现异常，请稍后重试。')
      break

    default:
      // 其余事件类型本切片没有产生者 —— 忽略即可。
      break
  }
}

/**
 * 处理 `MESSAGE_COMPLETED` —— **即时渲染** + **回源重拉校准**。
 *
 * **顺序为什么是「先即时、后回源」** —— 即时渲染的价值就是**快**：
 * 事件到达即把答案摆出来，不必等一次额外的 HTTP 往返。
 * 回源重拉紧随其后，作用是**校准**（服务端版本可能与事件载荷有细微差异，
 * 且要把助手消息纳入服务端分配的 `seq` 体系）。
 * 若先回源再渲染，用户要多等一个往返 —— 与「即时」的初衷相反。
 *
 * @param 事件 任务事件。
 */
function 处理消息完成(事件: TaskEvent): void {
  const 内容 = 事件.payload['content']
  if (typeof 内容 === 'string') {
    流式内容.value = 内容
  }
  const 消息标识 = 事件.payload['message_id']
  流式消息ID.value = typeof 消息标识 === 'string' ? 消息标识 : ''

  状态文案.value = '整理回答中'
  void 回源重拉消息()
}

/**
 * 记录任务级错误 —— 沿用 Phase 1.3 的可读错误展示口径。
 *
 * **保留 `code` 与 `request_id`** —— 用户报障时要能对上后端日志。
 *
 * @param 事件 任务事件。
 * @param 默认文案 事件未带可读文案时的兜底。
 */
function 记录任务错误(事件: TaskEvent, 默认文案: string): void {
  const 载荷 = 事件.payload
  const 代码 = 载荷['error_code'] ?? 载荷['code']
  const 文案 = 载荷['message']

  错误信息.value = typeof 文案 === 'string' && 文案 !== '' ? 文案 : 默认文案
  错误码.value = typeof 代码 === 'string' ? 代码 : ''
  错误追踪ID.value = 当前请求ID.value
}

/**
 * 取消生成 —— **同时**断本地连接与通知后端。
 *
 * **为什么本地也要断** —— 后端的取消是**异步收敛**的（Worker 轮询
 * PG 状态后才置 `CANCELLED`）；本地连接留着只会继续收事件。
 *
 * **为什么不会渲染半截答案** —— 中断路径**不发** `MESSAGE_COMPLETED`
 * （规格 §12.4），而前端**只在** `MESSAGE_COMPLETED` 时写入流式内容，
 * 因此半截答案根本没有进入前端的机会。
 */
async function 取消生成(): Promise<void> {
  if (!生成中.value) {
    return
  }
  const 会话ID = 当前会话ID.value
  const 任务ID = 当前任务ID.value

  // 先断本地 —— 用户点「停止」要立刻有反馈。
  断开订阅()
  生成中.value = false
  状态文案.value = '已停止'

  if (会话ID === '' || 任务ID === '') {
    return
  }

  try {
    await 调取消任务(currentToken(), 会话ID, 任务ID)
  } catch (错误) {
    记录错误(错误)
  }

  // 回源校准 —— 助手消息是否落库由服务端说了算。
  void 回源重拉消息()
}

/**
 * 断开 SSE 订阅 —— **不重连**。
 *
 * **什么时候断** —— 切换会话、组件卸载、用户取消、收到终态事件。
 */
function 断开订阅(): void {
  中断控制器?.abort()
  中断控制器 = null
  订阅句柄?.close()
  订阅句柄 = null
}

/** 复位生成态 —— 清理状态文案与流式内容。 */
function 复位生成态(): void {
  生成中.value = false
  状态文案.value = ''
  流式内容.value = ''
  流式消息ID.value = ''
  当前任务ID.value = ''
}

/** 退出登录 —— 清状态并回登录页。 */
async function 退出登录(): Promise<void> {
  断开订阅()
  复位生成态()
  logout()
  await 路由.push({ name: 'login' })
}

/**
 * 记录错误 —— 展示**面向用户**的文案，并保留 `code` 与 `request_id` 供对账。
 *
 * @param 错误 捕获到的异常。
 */
function 记录错误(错误: unknown): void {
  if (错误 instanceof ApiError) {
    错误信息.value = 错误.message
    错误码.value = 错误.code
    错误追踪ID.value = 错误.requestId
    return
  }
  错误信息.value = 错误 instanceof Error ? 错误.message : String(错误)
  错误码.value = ''
  错误追踪ID.value = ''
}

/** 清除错误。 */
function 清除错误(): void {
  错误信息.value = ''
  错误码.value = ''
  错误追踪ID.value = ''
}
</script>

<template>
  <el-container class="chat-page">
    <el-aside class="chat-page__aside" width="280px">
      <SessionSidebar
        :sessions="会话列表"
        :titles="标题表"
        :current-session-id="当前会话ID"
        :user-display-name="currentUser()?.displayName ?? ''"
        :creating="建会话中"
        @select="选中会话"
        @create="新建会话"
        @logout="退出登录"
      />
    </el-aside>

    <el-main class="chat-page__main">
      <el-alert
        v-if="错误信息"
        class="chat-page__alert"
        type="error"
        :closable="true"
        show-icon
        @close="清除错误"
      >
        <template #title>
          {{ 错误信息 }}
        </template>
        <div v-if="错误码 || 错误追踪ID" class="chat-page__error-meta">
          <span v-if="错误码">code: {{ 错误码 }}</span>
          <span v-if="错误追踪ID">request_id: {{ 错误追踪ID }}</span>
        </div>
      </el-alert>

      <div v-if="当前会话ID === ''" class="chat-page__placeholder">
        <el-empty description="选择左侧的会话，或新建一个会话开始对话" />
      </div>
      <MessageThread
        v-else
        :messages="消息列表"
        :sending="发送中"
        :generating="生成中"
        :status-text="状态文案"
        :streaming-content="即时内容"
        @send="发送消息"
        @cancel="取消生成"
      />
    </el-main>
  </el-container>
</template>

<style scoped>
.chat-page {
  height: 100vh;
}

.chat-page__aside {
  padding: 0;
  overflow: hidden;
}

.chat-page__main {
  display: flex;
  flex-direction: column;
  min-height: 0;
  padding: 0;
}

.chat-page__alert {
  margin: 12px 16px 0;
}

.chat-page__error-meta {
  display: flex;
  gap: 16px;
  margin-top: 4px;
  font-size: 12px;
  color: var(--el-text-color-secondary);
}

.chat-page__placeholder {
  flex: 1;
  display: flex;
  align-items: center;
  justify-content: center;
}
</style>
