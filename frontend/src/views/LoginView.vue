<script setup lang="ts">
/**
 * 登录页 —— Phase 1.3 六项之「登录」。
 *
 * **三个字段** —— 租户编码 / 用户名 / 口令。租户编码**必填**：
 * 用户名只在租户内唯一（后端契约）。
 *
 * **失败文案不二次加工** —— 后端统一错误信封的 `message` 已是
 * 面向用户的描述；前端**不**把它改写成「用户不存在」之类
 * （那既泄露账号是否存在，也与后端口径打架）。
 */
import { onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'

import { fetchHealth } from '../api/health'
import { 错误文案, login } from '../composables/useAuth'

const 路由 = useRouter()

const 租户编码 = ref('')
const 用户名 = ref('')
const 口令 = ref('')
const 提交中 = ref(false)
const 错误信息 = ref('')
const 后端状态 = ref<'未知' | '就绪' | '不可用'>('未知')

onMounted(async () => {
  try {
    const 结果 = await fetchHealth()
    后端状态.value = 结果.ready ? '就绪' : '不可用'
  } catch {
    后端状态.value = '不可用'
  }
})

async function 提交(): Promise<void> {
  if (提交中.value) {
    return
  }
  if (租户编码.value.trim() === '' || 用户名.value.trim() === '' || 口令.value === '') {
    错误信息.value = '请填写租户编码、用户名与口令。'
    return
  }

  提交中.value = true
  错误信息.value = ''
  try {
    await login(租户编码.value.trim(), 用户名.value.trim(), 口令.value)
    await 路由.push({ name: 'chat' })
  } catch (错误) {
    错误信息.value = 错误文案(错误)
  } finally {
    提交中.value = false
  }
}
</script>

<template>
  <el-container class="login-page">
    <el-main class="login-page__body">
      <el-card class="login-page__card">
        <template #header>
          <div class="login-page__header">
            <span class="login-page__title">Enterprise Agent</span>
            <el-tag
              :type="后端状态 === '就绪' ? 'success' : 后端状态 === '不可用' ? 'danger' : 'info'"
              size="small"
              disable-transitions
            >
              后端 {{ 后端状态 }}
            </el-tag>
          </div>
        </template>

        <el-alert
          v-if="错误信息"
          class="login-page__alert"
          type="error"
          :closable="false"
          :title="错误信息"
          show-icon
        />

        <el-form label-position="top" @submit.prevent="提交">
          <el-form-item label="租户编码">
            <el-input
              v-model="租户编码"
              placeholder="如 acme"
              autocomplete="organization"
              :disabled="提交中"
            />
          </el-form-item>

          <el-form-item label="用户名">
            <el-input
              v-model="用户名"
              placeholder="如 alice"
              autocomplete="username"
              :disabled="提交中"
            />
          </el-form-item>

          <el-form-item label="口令">
            <el-input
              v-model="口令"
              type="password"
              show-password
              autocomplete="current-password"
              :disabled="提交中"
              @keyup.enter="提交"
            />
          </el-form-item>

          <el-button
            class="login-page__submit"
            type="primary"
            :loading="提交中"
            @click="提交"
          >
            登录
          </el-button>
        </el-form>
      </el-card>
    </el-main>
  </el-container>
</template>

<style scoped>
.login-page {
  min-height: 100vh;
}

.login-page__body {
  display: flex;
  align-items: center;
  justify-content: center;
}

.login-page__card {
  width: 100%;
  max-width: 420px;
}

.login-page__header {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.login-page__title {
  font-size: 16px;
  font-weight: 600;
}

.login-page__alert {
  margin-bottom: 16px;
}

.login-page__submit {
  width: 100%;
}
</style>
