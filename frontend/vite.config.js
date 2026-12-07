import { fileURLToPath, URL } from 'node:url'

import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'

// 构建产物直接落到 ../web：FastAPI 的静态挂载继续挂在 `/`，一条 uvicorn 命令启动。
// 开发模式下由 Vite 代理到 8000 的 API（SSE 也能透传）。
const target = 'http://127.0.0.1:8000'

export default defineConfig({
  plugins: [vue()],
  resolve: {
    alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) },
  },
  build: {
    outDir: '../web',
    emptyOutDir: true,
    chunkSizeWarningLimit: 1200,
  },
  server: {
    port: 5173,
    proxy: {
      '/chat': target,
      '/changes': target,
      '/api': target,
      '/health': target,
    },
  },
})
