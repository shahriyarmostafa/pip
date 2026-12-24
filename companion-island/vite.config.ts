import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import { viteSingleFile } from 'vite-plugin-singlefile';

export default defineConfig(({ mode }) => ({
  plugins: [react(), ...(mode === 'demo' ? [viteSingleFile()] : [])],
  define: { __DEVPANEL__: JSON.stringify(mode !== 'production') },
  build: { outDir: mode === 'demo' ? 'dist-demo' : 'dist' },
  server: { port: 1420, strictPort: true },
}));
