import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// In development the ICU-MP service runs on :8054 and Vite proxies to it. In production the
// built files (dist/) are served by the ICU-MP service itself, same origin, no proxy.
const API = process.env.ICUMP_API ?? 'http://localhost:8054'

export default defineConfig({
  plugins: [react()],
  server: {
    port: 3054,
    proxy: { '/api': API, '/health': API, '/cds-services': API },
  },
  build: { outDir: 'dist', sourcemap: false, chunkSizeWarningLimit: 400 },
})
