<script setup lang="ts">
/**
 * 聊天主界面 —— Phase 1.3 的汇合点。
 *
 * **左栏**：会话列表 + 新建会话 + 退出登录；
 * **右栏**：当前会话的消息历史 + 输入发送。
 *
 * **消息列表以服务端事实为准**（ADR-0040 D7）——
 * 发完消息**回源重拉**历史，不做本地乐观拼接。
 *
 * **标题懒派生**（ADR-0040 D6）——
 * 未打开过的会话显示「新会话」；打开后由首条用户消息派生并就地回填。
 */
import { onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'

import { ApiError } from '../api/client'
import {
  createSession as 调建会话,
  listMessages as 调取消息,
  listSessions as 调列会话,
  sendMessage as 调发消息,
} from '../api/sessions'
import type { MessageItem, SessionSummary } from '../api/types'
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

const 错误信息 = ref('')
const 错误码 = ref('')
const 错误追踪ID = ref('')

onMounted(async () => {
  await 载入会话列表()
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

/** 发送消息 —— 成功后回源重拉历史。 */
async function 发送消息(内容: string): Promise<void> {
  if (发送中.value || 当前会话ID.value === '') {
    return
  }
  发送中.value = true
  try {
    await 调发消息(currentToken(), 当前会话ID.value, 内容)
    const 结果 = await 调取消息(currentToken(), 当前会话ID.value)
    消息列表.value = 结果.items
    标题表.value = {
      ...标题表.value,
      [当前会话ID.value]: deriveSessionTitle(结果.items),
    }
    清除错误()
  } catch (错误) {
    记录错误(错误)
  } finally {
    发送中.value = false
  }
}

/** 退出登录 —— 清状态并回登录页。 */
async function 退出登录(): Promise<void> {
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
        @send="发送消息"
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
