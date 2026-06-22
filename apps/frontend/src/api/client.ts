import axios from "axios";

// Vite proxies /api/* to backend in dev (vite.config.ts).
// In prod (nginx) the proxy is in nginx.conf. Same base path either way.
export const apiClient = axios.create({
  baseURL: "/api",
  headers: { Accept: "application/json" },
});
