/**
 * 路由 —— 两条路由 + 认证守卫（ADR-0040 D1）。
 *
 * **为什么用路由而不是条件渲染** —— 「当前界面」的手写状态机要自己实现
 * 四件事：刷新后回哪一页、后退行为、未登录访问聊天页拦在哪、
 * 深链接。而这四件恰好是路由器的既有语义。
 *
 * **守卫读的是已恢复的认证态** —— `main.ts` 在挂载路由**之前**调用
 * `restore()`，否则刷新页面会被误判为「未登录」。
 */

import { createRouter, createWebHistory } from 'vue-router'

import { isAuthenticated } from '../composables/useAuth'
import ChatView from '../views/ChatView.vue'
import LoginView from '../views/LoginView.vue'

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', redirect: '/chat' },
    { path: '/login', name: 'login', component: LoginView },
    { path: '/chat', name: 'chat', component: ChatView },
    // 单页应用没有 404 语义 —— 未匹配路径一律回聊天页。
    { path: '/:pathMatch(.*)*', redirect: '/chat' },
  ],
})

router.beforeEach((to) => {
  const 已登录 = isAuthenticated()

  if (!已登录 && to.name !== 'login') {
    return { name: 'login' }
  }
  if (已登录 && to.name === 'login') {
    return { name: 'chat' }
  }
  return true
})
