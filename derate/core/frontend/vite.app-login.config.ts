import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// Separate HTML and bundles: the gate must never fall back to the coordinator UI.
export default defineConfig({
  plugins: [react()],
  base: '/_derate/',
  publicDir: false,
  build: {
    outDir: 'dist/app-gate',
    emptyOutDir: true,
    assetsDir: 'assets',
    sourcemap: false,
    rollupOptions: { input: 'app-login.html' },
  },
})
