import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: { alias: [
    // Vite 5 で xterm 6.0.0 の ESM を再圧縮すると DECRQM で停止する（xtermjs/xterm.js#5800）。
    // 同梱の CommonJS 版を使う。CSS などのサブパスは置き換えない。
    { find: /^@xterm\/xterm$/, replacement: fileURLToPath(new URL("./node_modules/@xterm/xterm/lib/xterm.js", import.meta.url)) },
    // Import only WaveDrom's object renderer; its root entry also includes JS evaluators.
    { find: "cd-wavedrom-render", replacement: fileURLToPath(new URL("./node_modules/wavedrom/lib/render-any.js", import.meta.url)) },
    { find: "cd-wavedrom-stringify", replacement: fileURLToPath(new URL("./node_modules/onml/stringify.js", import.meta.url)) },
  ] },
  server: {
    proxy: {
      "/api": {
        target: "http://127.0.0.1:8765",
        changeOrigin: false,
        ws: true,
      },
    },
  },
  build: {
    chunkSizeWarningLimit: 600,
  },
});
