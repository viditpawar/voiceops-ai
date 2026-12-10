// Captures dashboard screenshots from a running instance (real data, nothing mocked).
//
//   node scripts/screenshots.mjs [baseUrl] [outDir] [--theme=light|dark|both] [--pages=overview,calls]
//
// Defaults: http://localhost:3000, ../../docs/screenshots, both themes, all pages.
import { mkdir } from "node:fs/promises";
import { resolve } from "node:path";
import { chromium } from "playwright";

const args = process.argv.slice(2);
const positional = args.filter((a) => !a.startsWith("--"));
const flag = (name, def) => args.find((a) => a.startsWith(`--${name}=`))?.split("=")[1] ?? def;

const base = (positional[0] ?? "http://localhost:3000").replace(/\/$/, "");
const out = resolve(positional[1] ?? new URL("../../../docs/screenshots", import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, "$1"));
const themes = flag("theme", "both") === "both" ? ["light", "dark"] : [flag("theme", "light")];
const only = flag("pages", "")?.split(",").filter(Boolean);

const PAGES = [
  { name: "overview", path: "/?range=24h" },
  { name: "calls", path: "/calls?range=24h" },
  { name: "reliability", path: "/reliability" },
  { name: "incidents", path: "/incidents?range=14d" },
  { name: "finops", path: "/finops?range=14d" },
  { name: "processing", path: "/processing" },
  { name: "simulations", path: "/simulations" },
  { name: "settings", path: "/settings" },
  // Detail pages: open the first item of a list.
  { name: "call-detail", path: "/calls?range=24h", follow: 'main a[href^="/calls/"]' },
  { name: "incident-detail", path: "/incidents", follow: 'main a[href^="/incidents/"]' },
];

await mkdir(out, { recursive: true });
// PW_CHANNEL=chrome uses an installed Chrome instead of Playwright's bundled Chromium.
const browser = await chromium.launch(process.env.PW_CHANNEL ? { channel: process.env.PW_CHANNEL } : {});
try {
  for (const theme of themes) {
    const ctx = await browser.newContext({ viewport: { width: 1440, height: 900 }, deviceScaleFactor: 1.5, colorScheme: theme });
    await ctx.addInitScript((t) => localStorage.setItem("voiceops-theme", t), theme);
    const page = await ctx.newPage();
    for (const p of PAGES.filter((p) => !only?.length || only.includes(p.name))) {
      await page.goto(base + p.path, { waitUntil: "networkidle" });
      await page.waitForSelector("main h1", { timeout: 20_000 });
      if (p.follow) {
        await page.locator(p.follow).first().click();
        await page.waitForURL((u) => u.pathname.split("/").length > 2, { timeout: 20_000 });
        await page.waitForLoadState("networkidle");
        await page.waitForSelector("main h1", { timeout: 20_000 });
      }
      await page.waitForTimeout(800); // let charts lay out
      const file = resolve(out, `${p.name}-${theme}.png`);
      await page.screenshot({ path: file, fullPage: true });
      console.log(file);
    }
    await ctx.close();
  }
} finally {
  await browser.close();
}
