import { bindings, defineConfig } from "cf/config";

export default defineConfig({
  worker: {
    name: "flowcue-muse-relay",
    compatibilityDate: "2026-12-01",
    entrypoint: "./src/index.ts",
    workersDev: true,
    previewUrls: false,
    env: {
      MUSE_VIDEOS: bindings.r2({ name: "flowcue-muse-videos" }),
      RELAY_SIGNING_KEY: bindings.secret(),
    },
  },
});
