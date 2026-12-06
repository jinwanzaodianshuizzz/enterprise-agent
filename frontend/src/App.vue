<script setup lang="ts">
import { onMounted, ref } from 'vue'

import { fetchHealth } from './api/client'

/**
 * 骨架首页 —— **只做一件事**：确认前端能连上后端。
 *
 * **刻意不含聊天功能** —— 登录 / 会话列表 / 消息发送 / SSE 流式接收 /
 * Markdown 渲染 / 生成中断属 **Phase 1.3**，不属脚手架阶段。
 * 脚手架的目标是「**能构建、能跑起来、能连上后端**」。
 */
const healthState = ref<'未知' | '就绪' | '不可用'>('未知')
const errorMessage = ref('')

onMounted(async () => {
  try {
    const result = await fetchHealth()
    healthState.value = result.ready ? '就绪' : '不可用'
  } catch (error) {
    healthState.value = '不可用'
    errorMessage.value = error instanceof Error ? error.message : String(error)
  }
})
</script>

<template>
  <el-container class="skeleton-page">
    <el-header class="skeleton-page__header">
      <h1 class="skeleton-page__title">Enterprise Agent</h1>
    </el-header>

    <el-main class="skeleton-page__body">
      <el-card class="skeleton-page__card">
        <template #header>后端连通性</template>

        <el-tag :type="healthState === '就绪' ? 'success' : 'info'" disable-transitions>
          {{ healthState }}
        </el-tag>

        <el-alert
          v-if="errorMessage"
          class="skeleton-page__alert"
          type="warning"
          :closable="false"
          :title="errorMessage"
          description="确认后端已启动（默认 http://127.0.0.1:8000），或用 EA_API_PROXY_TARGET 指定地址。"
        />

        <p class="skeleton-page__note">
          当前是<strong>最小前端骨架</strong>：能构建、能运行、能连上后端。
          聊天功能（登录、会话列表、消息发送、SSE 流式接收、Markdown 渲染、生成中断）
          属 Phase 1.3，尚未实现。
        </p>
      </el-card>
    </el-main>
  </el-container>
</template>
