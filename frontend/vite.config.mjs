import { defineConfig } from 'vite';

const proxy = {
  '/api': 'http://127.0.0.1:8103',
  '/health/': 'http://127.0.0.1:8103',
};

export default defineConfig({
  server: {
    host: '127.0.0.1',
    port: 5103,
    strictPort: true,
    proxy,
  },
  preview: { host: '127.0.0.1', port: 5103, strictPort: true, proxy },
  build: { outDir: '../dist', assetsDir: 'static', emptyOutDir: true },
});
