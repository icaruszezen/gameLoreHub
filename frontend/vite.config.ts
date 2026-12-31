import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, '..', ['GAMELORE_', 'VITE_'])
  const rawHost = env.GAMELORE_HOST || '127.0.0.1'
  const proxyHost = rawHost === '0.0.0.0' ? '127.0.0.1' : rawHost
  const proxyPort = env.GAMELORE_PORT || '8000'
  const backendTarget = env.VITE_BACKEND_TARGET || `http://${proxyHost}:${proxyPort}`

  return {
    plugins: [react()],
    server: {
      host: '127.0.0.1',
      port: 5173,
      proxy: {
        '/api': {
          target: backendTarget,
          changeOrigin: true,
          timeout: 90_000,
          proxyTimeout: 90_000,
        },
        '/mcp': {
          target: backendTarget,
          changeOrigin: true,
          timeout: 90_000,
          proxyTimeout: 90_000,
        },
      },
    },
    build: {
      outDir: 'dist',
      emptyOutDir: true,
    },
  }
})
