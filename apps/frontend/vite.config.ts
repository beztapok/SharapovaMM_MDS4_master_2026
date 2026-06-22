import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import path from "node:path";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      "@": path.resolve(__dirname, "./src"),
    },
  },
  server: {
    host: "0.0.0.0",
    port: 5173,
    proxy: {
      // ORDER MATTERS — more-specific prefix first. Vite uses first match.
      // Phase 2 agent endpoints live under /api/agent/* — routed to the
      // separate agent-api container (see specs/phase-2-rag/plan.md §1.1).
      "/api/agent": {
        target: "http://agent-api:8002",
        changeOrigin: true,
      },
      // Phase 1 backend (everything else under /api).
      "/api": {
        target: "http://backend:8000",
        changeOrigin: true,
      },
    },
  },
});
