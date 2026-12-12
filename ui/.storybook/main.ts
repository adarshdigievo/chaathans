import type { StorybookConfig } from "@storybook/react-vite";
import { fileURLToPath } from "node:url";
const config: StorybookConfig = {
  stories: ["../playground/*.stories.tsx"],
  framework: {
    name: "@storybook/react-vite",
    options: { builder: { viteConfigPath: fileURLToPath(new URL("../playground/vite.config.ts", import.meta.url)) } },
  },
  staticDirs: ["../public"],
  core: { disableTelemetry: true },
};
export default config;
