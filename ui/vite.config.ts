import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Built files go inside the Python package, where `phototrail app` serves them.
export default defineConfig({
  plugins: [react()],
  build: { outDir: "../phototrail/web", emptyOutDir: true, chunkSizeWarningLimit: 900 },
  server: { proxy: { "/api": { target: "http://127.0.0.1:8765", changeOrigin: true } } },
});
