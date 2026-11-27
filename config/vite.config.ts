import { defineConfig } from "vite";
import { fileURLToPath } from "node:url";

export default defineConfig({
  root: fileURLToPath(new URL("../src/renderer", import.meta.url)),
  build: {
    outDir: fileURLToPath(new URL("../build/artifacts/renderer", import.meta.url)),
    emptyOutDir: true,
  },
});
