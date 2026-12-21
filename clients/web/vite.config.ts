import { fileURLToPath } from 'node:url'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

const client = fileURLToPath(new URL('../typescript/src', import.meta.url))

export default defineConfig({
  plugins: [react()],
  // Reuse the tested reference client (API calls, pinned tokens, pre-sign checks) as is.
  resolve: { alias: { '@client': client }, dedupe: ['ethers'] },
  server: {
    port: 5173,
    strictPort: true,
    fs: { allow: ['..'] },
    // Same-origin in development: no CORS setup needed on the backend.
    proxy: { '/api': { target: process.env.API_URL ?? 'http://127.0.0.1:8000', changeOrigin: false } },
  },
})
