import { defineConfig, devices } from '@playwright/test';

export default defineConfig({
  testDir: './e2e',
  use: { baseURL: 'http://localhost:4173' },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
  webServer: {
    command: 'npm run build && npm run preview -- --port 4173 --strictPort',
    url: 'http://localhost:4173',
    // A request that no test answers must fail, not reach a server that runs on
    // port 9000 of this computer.
    env: { MOBAIDE_WEB_PROXY_TARGET: 'http://127.0.0.1:9' },
    reuseExistingServer: !process.env.CI,
    timeout: 120_000,
  },
});
