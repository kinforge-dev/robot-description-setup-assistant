import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import pkg from "./package.json";

// "hosted" is the website without a server, see docs/architecture.md. Its paths are relative,
// because it can be in a folder, such as https://<user>.github.io/<repository>/.
export default defineConfig(({ mode }) => ({
  plugins: [react()],
  // The version of the release, shown on the start screen. See CHANGELOG.md.
  define: { __APP_VERSION__: JSON.stringify(pkg.version) },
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
    // The App tests click through the whole page. With coverage on a CI runner they take three
    // or four times as long as here: a step through every kind of part took 5.3 s there.
    testTimeout: 15_000,
    // npm run test:coverage, in CI too. A floor a little below what the tests reach (#204).
    coverage: {
      provider: "v8",
      include: ["src/**/*.{ts,tsx}"],
      exclude: ["src/__tests__/**", "src/test-setup.ts", "src/**/*.d.ts"],
      reporter: ["text-summary", "html"],
      thresholds: { statements: 77, branches: 74, functions: 78, lines: 79 },
    },
  },
}));
