import { defineConfig } from 'vitest/config';
import type { Connect } from 'vite';
import react from '@vitejs/plugin-react';

const labBookmark: Connect.NextHandleFunction = (req, res, next) => {
  const url = new URL(req.originalUrl ?? '/', 'http://localhost');
  if (/^\/admin\/?$/.test(url.pathname)) {
    res.writeHead(307, { Location: '/' + url.search });
    res.end();
  } else {
    next();
  }
};

export default defineConfig({
  appType: 'mpa',
  plugins: [
    react(),
    {
      name: 'lab-bookmark',
      configureServer(server) {
        server.middlewares.use(labBookmark);
      },
      configurePreviewServer(server) {
        server.middlewares.use(labBookmark);
      },
    },
  ],
  server: { proxy: { '/api': { target: 'http://127.0.0.1:8000', ws: true } } },
  test: { environment: 'jsdom', setupFiles: './src/test-setup.ts', css: false },
});
