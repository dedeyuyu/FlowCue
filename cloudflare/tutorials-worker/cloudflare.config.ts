import { bindings, defineConfig } from "cf/config";

export default defineConfig({
  worker: {
    name: "flowcue-tutorials",
    compatibilityDate: "2026-12-01",
    entrypoint: "./src/index.ts",
    workersDev: true,
    previewUrls: false,
    env: {
      TUTORIALS: bindings.r2({ name: "flowcue-tutorials" }),
      TUTORIAL_PASSWORD: bindings.secret(),
      SIGNING_KEY: bindings.secret(),
      LOGIN_LIMITER: bindings.rateLimit({
        namespace: "1001",
        simple: {
          limit: 10,
          period: 60,
        },
      }),
    },
  },
});
