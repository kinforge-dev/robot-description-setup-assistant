// cd frontend && npx vite build --config ../prototypes/composition/vite.config.mjs --mode hosted
import { resolve } from "node:path";

const here = import.meta.dirname;
const react = (await import(resolve(here, "../../frontend/node_modules/@vitejs/plugin-react/dist/index.js"))).default;

export default {
  root: resolve(here, "../../frontend"),
  base: "./",
  build: { outDir: resolve(here, "dist"), emptyOutDir: true },
  plugins: [react(), {
    name: "composition",
    enforce: "pre",
    resolveId: (id, from) => (id === "./hosted" && from?.endsWith("/src/api.ts") ? resolve(here, "hosted.js") : null),
  }],
};
