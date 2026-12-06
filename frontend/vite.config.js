import { defineConfig, loadEnv } from "vite";

// Dev/preview server. "/api" is proxied to the backend, so the page and the API share one origin:
// that lets a single tunnel (ngrok) expose the whole app, and no CORS is needed.
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), "");
  const target = env.VITE_PROXY_TARGET || "http://127.0.0.1:8000";
  const allowedHosts = (env.VITE_ALLOWED_HOSTS || ".ngrok-free.app,.ngrok-free.dev,.ngrok.app,.ngrok.io")
    .split(",").map((h) => h.trim()).filter(Boolean);
  const server = {
    port: Number(env.VITE_PORT || 5173),
    host: "127.0.0.1",
    allowedHosts,                                   // Vite 6 rejects unknown Host headers (e.g. ngrok) otherwise
    proxy: { "/api": { target, changeOrigin: true } },
  };
  return { server, preview: { ...server, port: Number(env.VITE_PREVIEW_PORT || 4173) } };
});
