import { defineConfig } from "@playwright/test";

import liveConfig from "./playwright.config";

export default defineConfig(liveConfig, {
  testDir: "./offline",
  testIgnore: [],
});
