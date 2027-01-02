import react from '@vitejs/plugin-react';
import { defineConfig } from 'vite';

// Relative addresses, so the same build works under /app and inside a mobile shell.
export default defineConfig({
  base: './',
  plugins: [react()],
  build: { outDir: '../src/healthbot/web/static/app', emptyOutDir: true },
  server: { proxy: { '/api': 'http://localhost:8010' } },
});
