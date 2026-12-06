import { fileURLToPath, URL } from 'node:url'

import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'

/**
 * Vite 配置。
 *
 * **开发服务器把 `/api` 代理到后端** —— 前端与后端**同源**运行，
 * 免去 CORS 配置（后端已配 `EA_CORS_ORIGINS`，但本地开发走代理更省事）。
 *
 * **代理地址来自环境变量** —— 不同部署形态指向不同的后端地址，
 * 硬写死会让「连远端后端」这件事必须改代码。
 */
export default defineConfig({
  plugins: [vue()],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: process.env.EA_API_PROXY_TARGET ?? 'http://127.0.0.1:8000',
        changeOrigin: true,
      },
      '/health': {
        target: process.env.EA_API_PROXY_TARGET ?? 'http://127.0.0.1:8000',
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: 'dist',
    sourcemap: true,
  },
})
