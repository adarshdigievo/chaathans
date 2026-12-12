import { defineConfig } from "@playwright/test";
process.env.CHAATHANS_AGENT_UPDATE_CHECKS = "0";
export default defineConfig({
  testDir: "./tests",
  workers: 1,
  timeout: 45000,
  reporter: "list",
  use: {
    headless: true,
    viewport: { width: 1180, height: 800 },
    launchOptions: process.env.CHAATHANS_TEST_CHROME
      ? { executablePath: process.env.CHAATHANS_TEST_CHROME }
      : {},
  },
});
