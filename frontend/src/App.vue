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
const 健康状态 = ref<'未知' | '就绪' | '不可用'>('未知')
const 错误信息 = ref('')

onMounted(async () => {
  try {
    const 结果 = await fetchHealth()
    健康状态.value = 结果.就绪 ? '就绪' : '不可用'
  } catch (异常) {
    健康状态.value = '不可用'
    错误信息.value = 异常 instanceof Error ? 异常.message : String(异常)
  }
})
</script>

<template>
  <el-container class="骨架页">
    <el-header class="骨架页__页头">
      <h1 class="骨架页__标题">Enterprise Agent</h1>
    </el-header>

    <el-main class="骨架页__主体">
      <el-card class="骨架页__卡片">
        <template #header>后端连通性</template>

        <el-tag :type="健康状态 === '就绪' ? 'success' : 'info'" disable-transitions>
          {{ 健康状态 }}
        </el-tag>

        <el-alert
          v-if="错误信息"
          class="骨架页__告警"
          type="warning"
          :closable="false"
          :title="错误信息"
          description="确认后端已启动（默认 http://127.0.0.1:8000），或用 EA_API_PROXY_TARGET 指定地址。"
        />

        <p class="骨架页__说明">
          当前是<strong>最小前端骨架</strong>：能构建、能运行、能连上后端。
          聊天功能（登录、会话列表、消息发送、SSE 流式接收、Markdown 渲染、生成中断）
          属 Phase 1.3，尚未实现。
        </p>
      </el-card>
    </el-main>
  </el-container>
</template>
