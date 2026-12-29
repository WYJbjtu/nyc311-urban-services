import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

declare const process: { env: { CITYQUERY_RESEARCH?: string } };

export default defineConfig({
  // The launcher sets this flag. Expose only a boolean, never the environment.
  define: { 'import.meta.env.RESEARCH_BUILD': JSON.stringify(process.env.CITYQUERY_RESEARCH === '1') },
  plugins: [react()],
  build: { manifest: true },
  server: {
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,
    proxy: {
      '/health': 'http://127.0.0.1:8000',
      '/api/v1': 'http://127.0.0.1:8000',
    },
  },
});
