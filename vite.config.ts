import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, '.', 'VITE_')
  const proxy: Record<string, string> = {}
  if (env.VITE_API_PROXY) proxy['/api'] = env.VITE_API_PROXY
  return {
    plugins: [react(), tailwindcss()],
    server: { host: '0.0.0.0', proxy },
  }
})
