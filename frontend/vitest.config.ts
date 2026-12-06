import { fileURLToPath, URL } from 'node:url'

import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vitest/config'

/**
 * 前端测试配置。
 *
 * **与 `vite.config.ts` 共用别名** —— 测试里的 `@/` 解析必须与
 * 应用代码一致，否则「测的是另一个模块」。
 *
 * **环境 `jsdom`** —— 认证态要读写 `sessionStorage`。
 */
export default defineConfig({
  plugins: [vue()],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  test: {
    environment: 'jsdom',
    include: ['src/**/*.test.ts'],
  },
})
