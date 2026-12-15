import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: { alias: {
    // Import only WaveDrom's object renderer; its root entry also includes JS evaluators.
    "cd-wavedrom-render": fileURLToPath(new URL("./node_modules/wavedrom/lib/render-any.js", import.meta.url)),
    "cd-wavedrom-stringify": fileURLToPath(new URL("./node_modules/onml/stringify.js", import.meta.url)),
  } },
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
