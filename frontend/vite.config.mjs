import { defineConfig } from 'vite';

export default defineConfig({
  server: {
    host: '127.0.0.1',
    port: 5103,
    strictPort: true,
    proxy: {
      '/api': 'http://127.0.0.1:8103',
      '/health/': 'http://127.0.0.1:8103',
    },
  },
  preview: { host: '127.0.0.1', port: 5103, strictPort: true },
  build: { outDir: '../dist', emptyOutDir: true },
});
