import { defineConfig } from "vite";

// Serves the scene of the start screen animation. See render.py.
export default defineConfig({
  root: __dirname,
  publicDir: process.env.START_ANIMATION_FILES,
  define: { __APP_VERSION__: '"0"' },
  server: { port: 5199, fs: { allow: [`${__dirname}/..`] } },
});
