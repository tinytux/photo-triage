import { defineConfig } from "@playwright/test";

const serviceUrl = "http://127.0.0.1:8000";

export default defineConfig({
  testDir: "./tests",
  workers: 1,
  use: {
    baseURL: serviceUrl,
    trace: "retain-on-failure",
  },
  webServer: {
    command: "rm -rf /tmp/pt2-test-input /tmp/pt2-test-archive /tmp/pt2-browser-tests && mkdir -p /tmp/pt2-test-input /tmp/pt2-test-archive && python -m uvicorn app.main:create_app --factory --host 127.0.0.1 --port 8000",
    cwd: "..",
    env: { PT2_ARCHIVE: "/tmp/pt2-test-archive", PT2_STATE: "/tmp/pt2-browser-tests", PT2_SOURCES: '["/tmp/pt2-test-input"]',
      PT2_DEVICE_FOLDERS: '{"/tmp/pt2-test-input/burst-phone":"Test phone"}' },
    url: `${serviceUrl}/healthz`,
  },
});
