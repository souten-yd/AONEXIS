// The diagram input is synthetic. No real conversations, hardware specs or provider calls.
import { expect, test } from "@playwright/test";
import { establishSession, hasSession } from "./support/session";
import { presetExpert } from "./support/expert";

const convId = "9abc1234abcd1234";
const fence = (type: string, body: string) => ["```" + type, body, "```"].join("\n");
const GTM = 'flowchart LR\nA["GTM タイマ"] --> B["PWM 出力"]\nB --> C["ゲート制御"]';
const PWM = '{"signal":[{"name":"搬送波","wave":"p......."},{"name":"PWM 指令","wave":"01..0..."}]}';

for (const [width, theme] of [[320, "light"], [390, "dark"], [1280, "light"], [1280, "dark"]] as const) {
  test(`technical diagrams ${width}px ${theme}`, async ({ page, context }) => {
    test.skip(!hasSession(), "E2E credentials required");
    await page.setViewportSize({ width, height: 850 });
    await establishSession(page, context);
    await presetExpert(page, width > 390);
    await page.addInitScript(({ theme, convId }) => {
      localStorage.setItem("cd-theme", theme);
      localStorage.setItem("cd-chat-conversation", convId);
    }, { theme, convId });
    const outbound: string[] = [];
    await page.route("**/*", route => {
      if (new URL(route.request().url()).origin === new URL(page.url()).origin || route.request().url().startsWith("blob:")) return route.fallback();
      outbound.push(route.request().url()); return route.abort();
    });
    const row = { role: "assistant", thinking: "", status: "completed", job_id: null,
      error: "", created_at: "2026-12-14T00:00:00Z", model: "test" };
    const wave = fence("wavedrom", PWM);
    await page.route(`**/api/v1/chat/conversations/${convId}/messages`, route =>
      route.fulfill({ json: { conversation: { id: convId, title: "図の試験" }, messages: [
        { ...row, id: "abcd1234abcd1234", content: "概念図・実機仕様ではない。\n\n" + fence("mermaid", GTM), meta: { mode: "chat" } },
        { ...row, id: "bcde1234abcd1234", content: wave, meta: { mode: "code", timeline: [{ k: "x", from: 0, to: wave.length }] } },
        { ...row, id: "cdef1234abcd1234", content: fence("mermaid", GTM), role: "user", meta: {} },
        { ...row, id: "defa1234abcd1234", content: fence("mermaid", GTM + '\nclick A "https://forbidden.invalid"'), meta: {} },
        { ...row, id: "efab1234abcd1234", content: fence("wavedrom", '{"signal":[{"name":["a",{"href":"https://forbidden.invalid"},"no"],"wave":"01"}]}'), meta: {} },
        { ...row, id: "fabc1234abcd1234", content: fence("wavedrom", PWM), status: "failed", meta: {} },
        { ...row, id: "fabf1234abcd1234", content: "```mermaid\n" + GTM, meta: {} },
      ] } }));
    await context.grantPermissions(["clipboard-read", "clipboard-write"]);
    await page.goto("/assistant");
    const cards = page.locator("[data-technical-diagram]");
    await expect(cards).toHaveCount(2);
    const flow = cards.filter({ has: page.getByText("構成図", { exact: true }) });
    const timing = cards.filter({ has: page.getByText("タイミング図", { exact: true }) });
    for (const [card, label] of [[flow, "構成図"], [timing, "タイミング図"]] as const) {
      await card.scrollIntoViewIfNeeded();
      await expect(card.getByRole("img", { name: label })).toBeVisible();
      await expect.poll(() => card.getByRole("img", { name: label }).evaluate(img => (img as HTMLImageElement).naturalWidth)).toBeGreaterThan(0);
      await card.getByRole("button", { name: "拡大" }).click();
      const dialog = page.getByRole("dialog", { name: `${label}の拡大` });
      await expect(dialog).toBeVisible();
      await page.keyboard.press("Escape");
      await expect(dialog).toBeHidden();
      const dl = card.getByRole("link", { name: "SVG保存" });
      await expect(dl).toHaveAttribute("download", /assistant-.*\.svg/);
      const svg = await dl.evaluate(async el => (await fetch((el as HTMLAnchorElement).href)).text());
      expect(svg).not.toMatch(/foreignObject|<script|https?:\/\/(?!www\.w3\.org)/i);
      const parsed = await page.evaluate(raw => {
        const xml = new DOMParser().parseFromString(raw, "image/svg+xml");
        return { labels: Array.from(xml.querySelectorAll("text"), node => node.textContent ?? ""),
          paths: xml.querySelectorAll("path").length, edges: xml.querySelectorAll(".flowchart-link[marker-end]").length };
      }, svg);
      expect(parsed.labels.join(" ")).toContain(label === "構成図" ? "GTM タイマ" : "PWM 指令");
      expect(parsed.paths).toBeGreaterThan(0);
      if (label === "構成図") expect(parsed.edges).toBe(2);
      const downloaded = page.waitForEvent("download");
      await dl.click();
      expect((await downloaded).suggestedFilename()).toMatch(/^assistant-(mermaid|wavedrom)\.svg$/);
      await card.getByRole("button", { name: "原文をコピー" }).click();
      await expect(card.getByRole("status")).toHaveText("コピーしました");
      await expect.poll(() => page.evaluate(() => navigator.clipboard.readText())).toBe(label === "構成図" ? GTM : PWM);
      await card.getByText("原文を表示").click();
      await expect(card.getByRole("button", { name: "コードをコピー" })).toBeVisible();
    }
    expect(outbound).toEqual([]);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    await page.reload();
    await expect(page.locator("[data-technical-diagram]")).toHaveCount(2);
  });
}
