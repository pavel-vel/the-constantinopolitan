import { defineConfig } from "astro/config";

export default defineConfig({
  site: "https://pavel-vel.github.io",
  base: "/the-constantinopolitan",
  trailingSlash: "always",
  output: "static",
  build: { inlineStylesheets: "always" },
});
