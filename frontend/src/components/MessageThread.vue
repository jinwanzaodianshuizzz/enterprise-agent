<script setup lang="ts">
/**
 * 消息区 —— Phase 1.3 六项之「消息发送」与「Markdown 消息渲染」。
 *
 * **发送后回源重拉历史**（ADR-0040 D7）—— 不做本地乐观拼接：
 * `seq` 由服务端分配，本地猜的序号会与服务端事实冲突；
 * POST 失败时本地已插的消息会与服务端事实冲突。
 *
 * **Phase 2.0c 增量** —— 增加「生成中」态：状态文案 + 停止按钮 +
 * `MESSAGE_COMPLETED` 到达时的**即时渲染**气泡。
 */
import { computed, nextTick, ref, watch } from 'vue'
import { ElScrollbar } from 'element-plus'

import type { MessageItem } from '../api/types'

import MessageBubble from './MessageBubble.vue'

const props = defineProps<{
  messages: MessageItem[]
  /** 请求在途（提交中）—— 禁用输入框。 */
  sending: boolean
  /** 是否有进行中的任务 —— 决定是否渲染停止按钮。 */
  generating: boolean
  /** 状态文案 —— 如「正在思考」「已停止」。 */
  statusText: string
  /** 即时渲染的助手内容 —— `MESSAGE_COMPLETED` 的 `content`。 */
  streamingContent: string
}>()

const emit = defineEmits<{
  (event: 'send', content: string): void
  (event: 'cancel'): void
}>()

const 输入内容 = ref('')
const 滚动条 = ref<InstanceType<typeof ElScrollbar> | null>(null)

const 可发送 = computed(
  () => !props.sending && !props.generating && 输入内容.value.trim() !== '',
)

/** 是否要渲染「生成中」区域 —— 有状态文案或有即时内容。 */
const 显示生成区 = computed(() => props.statusText !== '' || props.streamingContent !== '')

/**
 * 即时渲染用的临时消息 —— 复用 `MessageBubble` 的 Markdown 渲染。
 *
 * **为什么要复用** —— Markdown 渲染规则（`markdown-it` + `html: false`）
 * 必须只有一处实现（ADR-0040 D3）；临时气泡与历史消息**必须**同规则，
 * 否则「即时渲染」与「回源校准」后的显示会不一致。
 */
const 临时消息 = computed<MessageItem>(() => ({
  messageId: '__streaming__',
  role: 'assistant',
  content: props.streamingContent,
  seq: -1,
  createdAt: '',
}))

/**
 * 滚到底部。
 *
 * **新消息要看得见** —— 不滚到底的话，最后一条（往往是刚到的助手回复）
 * 正好落在视口外，用户会以为「没回复」。
 *
 * **用一个大数值** —— 浏览器会把 ``scrollTop`` 夹到实际可滚动上限，
 * 无需先量出内容高度。
 */
function 滚到底部(): void {
  void nextTick(() => {
    滚动条.value?.setScrollTop(Number.MAX_SAFE_INTEGER)
  })
}

watch(
  () => props.messages.length,
  () => {
    滚到底部()
  },
)

watch(
  () => props.streamingContent,
  () => {
    滚到底部()
  },
)

function 发送(): void {
  if (!可发送.value) {
    return
  }
  emit('send', 输入内容.value.trim())
  输入内容.value = ''
}
</script>

<template>
  <div class="thread">
    <el-scrollbar ref="滚动条" class="thread__scroll">
      <div class="thread__list">
        <el-empty
          v-if="messages.length === 0"
          description="还没有消息 —— 发一句话试试。"
        />
        <MessageBubble
          v-for="消息 in messages"
          :key="消息.messageId"
          :message="消息"
        />

        <!-- 生成中区域：状态文案 + 即时渲染的助手内容 + 停止按钮 -->
        <div v-if="显示生成区" class="thread__pending">
          <MessageBubble v-if="streamingContent" :message="临时消息" />
          <div class="thread__pending-bar">
            <span class="thread__status">{{ statusText }}</span>
            <el-button
              v-if="generating"
              class="thread__stop"
              size="small"
              plain
              @click="emit('cancel')"
            >
              停止
            </el-button>
          </div>
        </div>
      </div>
    </el-scrollbar>

    <div class="thread__composer">
      <el-input
        v-model="输入内容"
        type="textarea"
        :rows="3"
        resize="none"
        placeholder="输入消息，Ctrl/⌘ + Enter 发送"
        :disabled="sending || generating"
        @keydown.ctrl.enter.prevent="发送"
        @keydown.meta.enter.prevent="发送"
      />
      <el-button
        class="thread__send"
        type="primary"
        :loading="sending"
        :disabled="!可发送"
        @click="发送"
      >
        发送
      </el-button>
    </div>
  </div>
</template>

<style scoped>
.thread {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
}

.thread__scroll {
  flex: 1;
  min-height: 0;
}

.thread__list {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 16px;
}

.thread__pending {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.thread__pending-bar {
  display: flex;
  align-items: center;
  gap: 12px;
  padding-left: 2px;
}

.thread__status {
  font-size: 13px;
  color: var(--el-text-color-secondary);
}

.thread__composer {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px 16px 16px;
  border-top: 1px solid var(--el-border-color-light);
}

.thread__send {
  align-self: flex-end;
}
</style>
