import { defineConfig } from "@playwright/test";

const serviceUrl = "http://127.0.0.1:8000";

export default defineConfig({
  testDir: "./tests",
  use: {
    baseURL: serviceUrl,
    trace: "retain-on-failure",
  },
  webServer: {
    command: "python -m uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000",
    cwd: "..",
    url: `${serviceUrl}/healthz`,
  },
});
