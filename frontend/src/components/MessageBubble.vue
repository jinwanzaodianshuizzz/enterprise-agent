<script setup lang="ts">
/**
 * 单条消息 —— Markdown 渲染（ADR-0040 D3）。
 *
 * **`html: false` 是安全底线** —— 渲染结果要经 `v-html` 注入 DOM；
 * 开启内嵌 HTML 解析会让**模型输出与用户输入**里的
 * `<script>` / `<img onerror>` 被当作 HTML 执行 —— 一条真实的 XSS 通道。
 * `html: false` 下 `<` 被转义成实体，Markdown 里的 HTML 只是文本。
 */
import { computed } from 'vue'
import MarkdownIt from 'markdown-it'

import type { MessageItem } from '../api/types'

const props = defineProps<{ message: MessageItem }>()

/**
 * markdown-it 实例。
 *
 * **单例** —— 实例有内部状态，重复创建没有必要。
 */
const 渲染器 = new MarkdownIt({
  html: false,
  linkify: true,
  breaks: true,
})

/** 渲染结果 —— 交给 `v-html`。 */
const 渲染结果 = computed(() => 渲染器.render(props.message.content))

/** 是否是用户消息 —— 决定对齐方向。 */
const 是用户 = computed(() => props.message.role === 'user')
</script>

<template>
  <div class="bubble" :class="是用户 ? 'bubble--user' : 'bubble--assistant'">
    <div class="bubble__role">{{ message.role }}</div>
    <!-- eslint-disable-next-line vue/no-v-html --  html: false 已禁用内嵌 HTML 解析 -->
    <div class="bubble__body markdown-body" v-html="渲染结果" />
  </div>
</template>

<style scoped>
.bubble {
  display: flex;
  flex-direction: column;
  gap: 4px;
  max-width: 78%;
  padding: 10px 14px;
  border-radius: 10px;
  background: var(--el-fill-color-light);
}

.bubble--user {
  align-self: flex-end;
  background: var(--el-color-primary-light-9);
}

.bubble--assistant {
  align-self: flex-start;
}

.bubble__role {
  font-size: 11px;
  color: var(--el-text-color-secondary);
  text-transform: uppercase;
  letter-spacing: 0.04em;
}

.bubble__body {
  font-size: 14px;
  line-height: 1.7;
  word-break: break-word;
}
</style>
