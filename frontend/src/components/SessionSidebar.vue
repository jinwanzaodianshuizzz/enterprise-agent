<script setup lang="ts">
/**
 * 会话侧栏 —— Phase 1.3 六项之「会话列表」与「新建会话」。
 *
 * **标题是派生出来的**（ADR-0040 D6）—— 后端 `title` 列恒为 `NULL`，
 * 标题由**首条用户消息**派生；未打开过的会话显示「新会话」，
 * 打开后由父组件回填。
 */
import type { SessionSummary } from '../api/types'

defineProps<{
  sessions: SessionSummary[]
  titles: Record<string, string>
  currentSessionId: string
  userDisplayName: string
  creating: boolean
}>()

const emit = defineEmits<{
  (event: 'select', sessionId: string): void
  (event: 'create'): void
  (event: 'logout'): void
}>()

/**
 * 取会话的显示标题。
 *
 * @param session 会话摘要。
 * @param titles 父组件回填的派生标题。
 * @returns 显示标题。
 */
function 显示标题(session: SessionSummary, titles: Record<string, string>): string {
  return titles[session.sessionId] ?? session.title ?? '新会话'
}

/**
 * 格式化时刻 —— 只到分钟，去掉秒与毫秒。
 *
 * @param iso ISO 8601 时刻。
 * @returns 形如 `12-06 14:32` 的文本。
 */
function 格式化时刻(iso: string): string {
  const 时刻 = new Date(iso)
  if (Number.isNaN(时刻.getTime())) {
    return ''
  }
  const 月 = String(时刻.getMonth() + 1).padStart(2, '0')
  const 日 = String(时刻.getDate()).padStart(2, '0')
  const 时 = String(时刻.getHours()).padStart(2, '0')
  const 分 = String(时刻.getMinutes()).padStart(2, '0')
  return `${月}-${日} ${时}:${分}`
}
</script>

<template>
  <div class="sidebar">
    <div class="sidebar__top">
      <div class="sidebar__user">
        <span class="sidebar__user-name">{{ userDisplayName }}</span>
      </div>
      <div class="sidebar__actions">
        <el-button
          type="primary"
          size="small"
          :loading="creating"
          @click="emit('create')"
        >
          新建会话
        </el-button>
        <el-button size="small" text @click="emit('logout')">退出登录</el-button>
      </div>
    </div>

    <el-scrollbar class="sidebar__scroll">
      <el-empty v-if="sessions.length === 0" description="还没有会话" :image-size="60" />
      <ul v-else class="sidebar__list">
        <li
          v-for="会话 in sessions"
          :key="会话.sessionId"
          class="sidebar__item"
          :class="{ 'sidebar__item--active': 会话.sessionId === currentSessionId }"
          @click="emit('select', 会话.sessionId)"
        >
          <span class="sidebar__item-title">{{ 显示标题(会话, titles) }}</span>
          <span class="sidebar__item-time">{{ 格式化时刻(会话.updatedAt) }}</span>
        </li>
      </ul>
    </el-scrollbar>
  </div>
</template>

<style scoped>
.sidebar {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  border-right: 1px solid var(--el-border-color-light);
  background: var(--el-bg-color);
}

.sidebar__top {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px;
  border-bottom: 1px solid var(--el-border-color-light);
}

.sidebar__user-name {
  font-size: 13px;
  font-weight: 600;
}

.sidebar__actions {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.sidebar__scroll {
  flex: 1;
  min-height: 0;
}

.sidebar__list {
  margin: 0;
  padding: 8px;
  list-style: none;
}

.sidebar__item {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 8px 10px;
  border-radius: 6px;
  cursor: pointer;
}

.sidebar__item:hover {
  background: var(--el-fill-color-light);
}

.sidebar__item--active {
  background: var(--el-color-primary-light-9);
}

.sidebar__item-title {
  font-size: 13px;
  line-height: 1.5;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.sidebar__item-time {
  font-size: 11px;
  color: var(--el-text-color-secondary);
}
</style>
