import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// "hosted" is the website without a server, see docs/architecture.md. Its paths are relative,
// because it can be in a folder, such as https://<user>.github.io/<repository>/.
export default defineConfig(({ mode }) => ({
  plugins: [react()],
  base: mode === "hosted" ? "./" : "/",
  build: { outDir: mode === "hosted" ? "dist-hosted" : "dist" },
  server: {
    proxy: {
      "/api": "http://127.0.0.1:8000",
      "/meshes-opt": "http://127.0.0.1:8000",
      "/meshes": "http://127.0.0.1:8000",
      "/ws": { target: "ws://127.0.0.1:8000", ws: true },
    },
  },
  test: {
    globals: true,
    environment: "jsdom",
    setupFiles: ["./src/test-setup.ts"],
  },
}));
